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
 * On QNX each missed deadline is also stamped with ClockCycles() — the timebase of the
 * kernel trace — so `deadline-ci` can replay a tracelogger capture and report which
 * thread actually held the CPU while the task was ready ("who stole the deadline?").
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
#include <unistd.h>

#ifdef __QNX__
#include <sys/neutrino.h> /* ClockPeriod(), ThreadCtl(), ClockCycles() */
#elif defined(__linux__)
#include <sys/syscall.h>
#endif

#define DL_US 1000L
#define DL_MS 1000000L
#define DL_S 1000000000L

#define DL_HIST_BUCKETS 16 /* power-of-two microsecond buckets: <1us, <2us, ... */
#define DL_MAX_MISS_RECORDS 256 /* per task: kept for trace-based root-cause analysis */
#define DL_MAX_THREADS 32

/* One missed deadline, timestamped in CPU cycles (ClockCycles() on QNX — the same clock
 * the QNX kernel trace uses), so deadline-ci can look up what the kernel was doing. */
typedef struct {
    long cycle;            /* index of the job in this task */
    uint64_t wake_cc;      /* when the task actually woke up */
    uint64_t done_cc;      /* when it called dl_mark_done() */
    long lateness_ns;      /* wake - scheduled release (so release = wake - lateness) */
    long response_ns;      /* done - release (as judged, after skipping lost releases) */
    long skipped;          /* releases lost before this job */
} dl_miss;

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
    long cur_skipped;
    uint64_t cur_wake_cc;
    long pid, tid;         /* set by dl_task_priority() from the task's own thread */
    dl_miss miss_rec[DL_MAX_MISS_RECORDS];
    long nmiss_rec;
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

/* CPU cycle counter. On QNX this is ClockCycles(), the timebase of kernel trace events. */
static inline uint64_t dl_cycles(void) {
#ifdef __QNX__
    return ClockCycles();
#else
    return 0;
#endif
}

static inline long dl_tid(void) {
#if defined(__QNX__)
    return (long)pthread_self(); /* on QNX a pthread_t is the kernel thread id */
#elif defined(__linux__)
    return (long)syscall(SYS_gettid);
#else
    return 0;
#endif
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

/* ---------- thread names ---------- */

/* Names show up in QNX traces/pidin and let deadline-ci say "logger" instead of "tid 3".
 * The registry is per translation unit: include deadline.h from one .c file per program. */
static struct { long tid; char name[32]; } dl_threads[DL_MAX_THREADS];
static int dl_nthreads;
static pthread_mutex_t dl_threads_lock = PTHREAD_MUTEX_INITIALIZER;

static inline void dl_name_thread(const char *name) {
#if defined(__QNX__) || defined(__linux__)
    pthread_setname_np(pthread_self(), name);
#endif
    pthread_mutex_lock(&dl_threads_lock);
    if (dl_nthreads < DL_MAX_THREADS) {
        dl_threads[dl_nthreads].tid = dl_tid();
        snprintf(dl_threads[dl_nthreads].name, sizeof dl_threads[0].name, "%s", name);
        dl_nthreads++;
    }
    pthread_mutex_unlock(&dl_threads_lock);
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
    t->pid = (long)getpid();
    t->tid = dl_tid();
    dl_name_thread(t->name);
}

/* First release is one period from now. */
static inline void dl_start(dl_task *t) {
    t->release = dl_now();
}

/* Sleep until the next release; returns lateness in ns. */
static inline long dl_wait_next(dl_task *t) {
    dl_ts_add(&t->release, t->period_ns);
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t->release, NULL);
    t->cur_wake_cc = dl_cycles();
    long late = dl_ts_diff(dl_now(), t->release);
    t->cur_lateness = late; /* record the true lateness of this release */
    t->cur_skipped = 0;
    /* If we woke more than a whole period late, the releases in between never ran:
     * count each one as a missed deadline and continue from the most recent release. */
    while (late > t->period_ns) {
        t->skipped++;
        t->cur_skipped++;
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
    if ((miss || t->cur_skipped) && t->nmiss_rec < DL_MAX_MISS_RECORDS) {
        dl_miss *m = &t->miss_rec[t->nmiss_rec++];
        m->cycle = t->n;
        m->wake_cc = t->cur_wake_cc;
        m->done_cc = dl_cycles();
        m->lateness_ns = t->cur_lateness;
        m->response_ns = resp;
        m->skipped = t->cur_skipped;
    }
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
    fprintf(f, "{\n  \"schema\": \"deadline-ci/1\",\n  \"program\": \"%s\",\n  \"pid\": %ld,\n",
            program, (long)getpid());
    fprintf(f, "  \"platform\": {\"os\": \"%s\", \"release\": \"%s\", \"machine\": \"%s\", "
               "\"tick_ns\": %ld},\n",
            u.sysname, u.release, u.machine, dl_tick_ns());
    fprintf(f, "  \"threads\": [");
    for (int i = 0; i < dl_nthreads; i++)
        fprintf(f, "%s{\"tid\": %ld, \"name\": \"%s\"}", i ? ", " : "", dl_threads[i].tid, dl_threads[i].name);
    fprintf(f, "],\n  \"tasks\": [\n");
    for (int i = 0; i < ntasks; i++) {
        dl_task *t = &tasks[i];
        fprintf(f, "    {\"name\": \"%s\", \"pid\": %ld, \"tid\": %ld, \"period_ns\": %ld, "
                   "\"priority\": %d, \"priority_applied\": %s, \"samples\": %ld, "
                   "\"missed_deadlines\": %ld, \"skipped_releases\": %ld,\n     ",
                t->name, t->pid, t->tid, t->period_ns, t->priority, t->priority_applied ? "true" : "false",
                t->n, t->missed + t->skipped, t->skipped);
        dl_json_stats(f, "lateness_ns", dl_compute(t->lateness, t->n));
        fprintf(f, ",\n     ");
        dl_json_stats(f, "response_ns", dl_compute(t->response, t->n));
        fprintf(f, ",\n     \"miss_records\": [");
        for (long k = 0; k < t->nmiss_rec; k++) {
            dl_miss *m = &t->miss_rec[k];
            fprintf(f, "%s{\"cycle\": %ld, \"wake_cc\": %llu, \"done_cc\": %llu, \"lateness_ns\": %ld, "
                       "\"response_ns\": %ld, \"skipped\": %ld}",
                    k ? ", " : "", m->cycle, (unsigned long long)m->wake_cc, (unsigned long long)m->done_cc,
                    m->lateness_ns, m->response_ns, m->skipped);
        }
        fprintf(f, "]}%s\n", i + 1 < ntasks ? "," : "");
    }
    fprintf(f, "  ]\n}\n");
}

#endif /* DEADLINE_H */
