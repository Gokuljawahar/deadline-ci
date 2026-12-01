/*
 * steal.c — a 5 ms "controller" loop and a "hog" thread share one CPU.
 * Codelab: "Who stole my deadline? Finding real-time bugs with QNX 8.0 kernel tracing"
 *
 *   qcc -Vgcc_ntox86_64 -O2 -o steal steal.c
 *   ./steal [hog_priority]        (default 60 = higher than the controller's 50)
 */
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#ifdef __QNX__
#include <sys/neutrino.h>
#endif

#define PERIOD_NS 5000000L   /* controller runs every 5 ms */
#define CYCLES    400        /* 2 seconds */

static volatile int stop;
static int hog_prio = 60;

static long ns_between(struct timespec a, struct timespec b) {
    return (b.tv_sec - a.tv_sec) * 1000000000L + (b.tv_nsec - a.tv_nsec);
}

static void setup_thread(const char *name, int prio) {
#ifdef __QNX__
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);   /* CPU 0 only */
#else
    cpu_set_t one; CPU_ZERO(&one); CPU_SET(0, &one);     /* Linux equivalent */
    pthread_setaffinity_np(pthread_self(), sizeof one, &one);
#endif
    pthread_setname_np(pthread_self(), name);               /* shows up in the trace */
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    fprintf(stderr, "%-10s pid %d tid %ld prio %d\n", name, getpid(), (long)pthread_self(), prio);
}

static void *hog(void *arg) {
    (void)arg;
    setup_thread("hog", hog_prio);
    while (!stop) {
        struct timespec s, now;
        clock_gettime(CLOCK_MONOTONIC, &s);
        do clock_gettime(CLOCK_MONOTONIC, &now); while (ns_between(s, now) < 8000000L); /* 8 ms busy */
        usleep(50000);                                                                   /* every 50 ms */
    }
    return NULL;
}

static void *controller(void *arg) {
    (void)arg;
    setup_thread("controller", 50);
    struct timespec next, now;
    long missed = 0, worst = 0;
    clock_gettime(CLOCK_MONOTONIC, &next);
    for (int i = 0; i < CYCLES; i++) {
        next.tv_nsec += PERIOD_NS;
        if (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        clock_gettime(CLOCK_MONOTONIC, &now);
        long late = ns_between(next, now);
        if (late > worst) worst = late;
        if (late > PERIOD_NS) missed++;       /* woke up after its own deadline */
    }
    printf("controller: %d cycles, %ld missed deadlines, worst wake-up %ld us late\n",
           CYCLES, missed, worst / 1000);
    return NULL;
}

int main(int argc, char **argv) {
    if (argc > 1) hog_prio = atoi(argv[1]);
    pthread_t c, h;
    pthread_create(&c, NULL, controller, NULL);
    pthread_create(&h, NULL, hog, NULL);
    pthread_join(c, NULL);
    stop = 1;
    pthread_join(h, NULL);
    return 0;
}
