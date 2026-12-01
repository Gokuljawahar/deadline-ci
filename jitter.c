#include <stdio.h>
#include <time.h>
#include <sched.h>

#define PERIOD_NS 10000000L   /* 10 ms */
#define LOOPS     1000

static long diff_ns(struct timespec a, struct timespec b) {
    return (a.tv_sec - b.tv_sec) * 1000000000L + (a.tv_nsec - b.tv_nsec);
}

int main(void) {
    struct sched_param sp = { .sched_priority = 50 };
    if (sched_setscheduler(0, SCHED_FIFO, &sp) != 0)
        perror("sched_setscheduler (run as root for real-time priority)");

    struct timespec next, now;
    clock_gettime(CLOCK_MONOTONIC, &next);
    long min = 1L << 62, max = 0, sum = 0;

    for (int i = 0; i < LOOPS; i++) {
        next.tv_nsec += PERIOD_NS;
        if (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        clock_gettime(CLOCK_MONOTONIC, &now);
        long late = diff_ns(now, next);      /* how late we woke up */
        if (late < min) min = late;
        if (late > max) max = late;
        sum += late;
    }
    printf("wake-up lateness over %d loops: min %ld us, avg %ld us, max %ld us\n",
           LOOPS, min / 1000, sum / LOOPS / 1000, max / 1000);
    return 0;
}
