/*
 * deadline.h — header-only timing instrumentation for periodic real-time tasks.
 *
 * Part of deadline-ci ("unit tests for time"). Builds on QNX 8.0 (qcc) and Linux (gcc).
 *
 * Usage:
 *   #include "deadline.h"          // include it FIRST, before system headers
 *
 *   dl_task t;
 *   dl_task_init(&t, "controller", 5 * DL_MS, 4096);
 *   dl_set_priority(50);            // SCHED_FIFO for the calling thread
 *   dl_start(&t);
 *   while (running) {
 *       dl_wait_next(&t);           // sleep until the next release, record lateness
 *       do_control_work();
 *       dl_mark_done(&t);           // record response time + deadline miss
 *   }
 *   dl_report_json(stdout, &t, 1, "brake-controller");
 *
 * Every release has an implicit deadline of (release + period). For each task we record:
 *   lateness  = actual wake-up time - scheduled release time
 *   response  = completion time     - scheduled release time
 *   missed    = completions after the deadline (response > period), plus releases that
 *               never ran because the task woke more than a whole period late
 *
 * The JSON written by dl_report_json() is what `deadline-ci check` compares against
 * the timing contracts in deadline.yaml.
 */
#ifndef DEADLINE_H
#define DEADLINE_H

#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE /* pthread_setaffinity_np */
#endif

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/utsname.h>
#include <time.h>

#ifdef __QNX__
#include <sys/neutrino.h> /* ClockPeriod(), ThreadCtl() */
#endif

#define DL_US 1000L
#define DL_MS 1000000L
#define DL_S 1000000000L

#define DL_HIST_BUCKETS 16 /* power-of-two microsecond buckets: <1us, <2us, ... */

typedef struct {
    const char *name;
    long period_ns;
    int priority;          /* requested SCHED_FIFO priority (0 = not set) */
    int priority_applied;  /* 1 if the OS accepted it */
    struct timespec release;
    long *lateness;        /* ns, one per completed cycle */
    long *response;        /* ns, one per completed cycle */
    long cap, n;
    long missed;           /* completions after release + period */
    long skipped;          /* releases skipped because we were > 1 period late */
    long cur_lateness;
} dl_task;

typedef struct {
    long min, max, mean, p50, p90, p99, p999;
    long hist[DL_HIST_BUCKETS];
} dl_stats;

/* ---------- time helpers ---------- */

static inline long dl_ts_diff(struct timespec a, struct timespec b) {
    return (long)(a.tv_sec - b.tv_sec) * DL_S + (a.tv_nsec - b.tv_nsec);
}

static inline void dl_ts_add(struct timespec *t, long ns) {
    t->tv_nsec += ns;
    while (t->tv_nsec >= DL_S) { t->tv_nsec -= DL_S; t->tv_sec++; }
}

static inline struct timespec dl_now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t;
}

/* Busy-spin for ns nanoseconds of wall time (simulated computation). */
static inline void dl_spin(long ns) {
    struct timespec start = dl_now();
    while (dl_ts_diff(dl_now(), start) < ns) { /* burn CPU */ }
}

/* ---------- scheduling helpers ---------- */

/* Set SCHED_FIFO priority for the calling thread. Returns 0 on success. */
static inline int dl_set_priority(int prio) {
    struct sched_param sp;
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = prio;
    return pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

/* Pin the calling thread to one CPU so tasks actually compete. Returns 0 on success. */
static inline int dl_pin_cpu(int cpu) {
#if defined(__QNX__)
    /* QNX: per-thread runmask, one bit per CPU. */
    if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)(1u << cpu)) == -1) return errno;
    return 0;
#elif defined(__linux__)
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    return pthread_setaffinity_np(pthread_self(), sizeof set, &set);
#else
    (void)cpu;
    return -1;
#endif
}

/* System clock tick in ns (QNX only; 0 elsewhere). Timer expirations are quantised to it. */
static inline long dl_tick_ns(void) {
#ifdef __QNX__
    struct _clockperiod cp;
    if (ClockPeriod(CLOCK_REALTIME, NULL, &cp, 0) == 0) return (long)cp.nsec;
#endif
    return 0;
}

/* Change the system clock tick (QNX only, needs root). Returns 0 on success. */
static inline int dl_set_tick_ns(long ns) {
#ifdef __QNX__
    struct _clockperiod cp;
    cp.nsec = (uint32_t)ns;
    cp.fract = 0;
    return ClockPeriod(CLOCK_REALTIME, &cp, NULL, 0) == 0 ? 0 : errno;
#else
    (void)ns;
    return -1;
#endif
}

/* ---------- task API ---------- */

static inline int dl_task_init(dl_task *t, const char *name, long period_ns, long max_samples) {
    memset(t, 0, sizeof *t);
    t->name = name;
    t->period_ns = period_ns;
    t->cap = max_samples;
    t->lateness = (long *)calloc((size_t)max_samples, sizeof(long));
    t->response = (long *)calloc((size_t)max_samples, sizeof(long));
    return (t->lateness && t->response) ? 0 : ENOMEM;
}

static inline void dl_task_free(dl_task *t) {
    free(t->lateness);
    free(t->response);
    t->lateness = t->response = NULL;
}

/* Record the priority this task runs at (call from the task's own thread). */
static inline void dl_task_priority(dl_task *t, int prio) {
    t->priority = prio;
    t->priority_applied = (dl_set_priority(prio) == 0);
}

/* First release is one period from now. */
static inline void dl_start(dl_task *t) {
    t->release = dl_now();
}

/* Sleep until the next release; returns lateness in ns. */
static inline long dl_wait_next(dl_task *t) {
    dl_ts_add(&t->release, t->period_ns);
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t->release, NULL);
    long late = dl_ts_diff(dl_now(), t->release);
    t->cur_lateness = late; /* record the true lateness of this release */
    /* If we woke more than a whole period late, the releases in between never ran:
     * count each one as a missed deadline and continue from the most recent release. */
    while (late > t->period_ns) {
        t->skipped++;
        dl_ts_add(&t->release, t->period_ns);
        late -= t->period_ns;
    }
    return t->cur_lateness;
}

/* Mark the end of this cycle's work. Returns 1 if the deadline was missed. */
static inline int dl_mark_done(dl_task *t) {
    long resp = dl_ts_diff(dl_now(), t->release);
    int miss = resp > t->period_ns;
    if (miss) t->missed++;
    if (t->n < t->cap) {
        t->lateness[t->n] = t->cur_lateness;
        t->response[t->n] = resp;
        t->n++;
    }
    return miss;
}

static inline int dl_full(const dl_task *t) { return t->n >= t->cap; }

/* ---------- statistics + JSON ---------- */

static int dl_cmp_long(const void *a, const void *b) {
    long x = *(const long *)a, y = *(const long *)b;
    return (x > y) - (x < y);
}

static inline long dl_pct(const long *sorted, long n, double p) {
    if (n <= 0) return 0;
    long idx = (long)(p * (double)(n - 1) + 0.5);
    if (idx >= n) idx = n - 1;
    return sorted[idx];
}

static inline dl_stats dl_compute(const long *v, long n) {
    dl_stats s;
    memset(&s, 0, sizeof s);
    if (n <= 0) return s;
    long *c = (long *)malloc((size_t)n * sizeof(long));
    if (!c) return s;
    memcpy(c, v, (size_t)n * sizeof(long));
    qsort(c, (size_t)n, sizeof(long), dl_cmp_long);
    long double sum = 0;
    for (long i = 0; i < n; i++) {
        sum += c[i];
        long us = c[i] / DL_US;
        int b = 0;
        while (b < DL_HIST_BUCKETS - 1 && us >= (1L << b)) b++;
        s.hist[b]++;
    }
    s.min = c[0];
    s.max = c[n - 1];
    s.mean = (long)(sum / n);
    s.p50 = dl_pct(c, n, 0.50);
    s.p90 = dl_pct(c, n, 0.90);
    s.p99 = dl_pct(c, n, 0.99);
    s.p999 = dl_pct(c, n, 0.999);
    free(c);
    return s;
}

static inline void dl_json_stats(FILE *f, const char *key, dl_stats s) {
    fprintf(f, "\"%s\": {\"min\": %ld, \"mean\": %ld, \"p50\": %ld, \"p90\": %ld, "
               "\"p99\": %ld, \"p999\": %ld, \"max\": %ld, \"hist_us_pow2\": [",
            key, s.min, s.mean, s.p50, s.p90, s.p99, s.p999, s.max);
    for (int i = 0; i < DL_HIST_BUCKETS; i++) fprintf(f, "%s%ld", i ? ", " : "", s.hist[i]);
    fprintf(f, "]}");
}

/* Write one JSON document describing all tasks of this program run. */
static inline void dl_report_json(FILE *f, dl_task *tasks, int ntasks, const char *program) {
    struct utsname u;
    memset(&u, 0, sizeof u);
    uname(&u);
    fprintf(f, "{\n  \"schema\": \"deadline-ci/1\",\n  \"program\": \"%s\",\n", program);
    fprintf(f, "  \"platform\": {\"os\": \"%s\", \"release\": \"%s\", \"machine\": \"%s\", "
               "\"tick_ns\": %ld},\n",
            u.sysname, u.release, u.machine, dl_tick_ns());
    fprintf(f, "  \"tasks\": [\n");
    for (int i = 0; i < ntasks; i++) {
        dl_task *t = &tasks[i];
        fprintf(f, "    {\"name\": \"%s\", \"period_ns\": %ld, \"priority\": %d, "
                   "\"priority_applied\": %s, \"samples\": %ld, \"missed_deadlines\": %ld, "
                   "\"skipped_releases\": %ld,\n     ",
                t->name, t->period_ns, t->priority, t->priority_applied ? "true" : "false",
                t->n, t->missed + t->skipped, t->skipped);
        dl_json_stats(f, "lateness_ns", dl_compute(t->lateness, t->n));
        fprintf(f, ",\n     ");
        dl_json_stats(f, "response_ns", dl_compute(t->response, t->n));
        fprintf(f, "}%s\n", i + 1 < ntasks ? "," : "");
    }
    fprintf(f, "  ]\n}\n");
}

#endif /* DEADLINE_H */
