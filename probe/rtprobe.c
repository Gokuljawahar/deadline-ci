/*
 * rtprobe — measures the timing noise of the environment itself.
 *
 * Runs an empty periodic task at real-time priority and reports how late each
 * release wakes up. deadline-ci runs this before the program under test so it can
 * tell a real regression apart from a noisy machine (e.g. QEMU on a busy host).
 *
 *   rtprobe [--period-us 10000] [--loops 1000] [--priority 50]
 *           [--load N] [--cpu C] [--tick-us T]
 *
 *   --load N   start N lower-priority busy threads competing for the CPU
 *   --cpu C    pin the probe (and load threads) to CPU C
 *   --tick-us  QNX only: set the system clock tick before measuring (needs root)
 *
 * Output: one deadline-ci/1 JSON document on stdout.
 */
#include "deadline.h"

static volatile int g_stop;
static int g_cpu = -1;

static void *load_thread(void *arg) {
    (void)arg;
    if (g_cpu >= 0) dl_pin_cpu(g_cpu);
    while (!g_stop) { /* burn CPU at default (lower) priority */ }
    return NULL;
}

static long arg_long(int argc, char **argv, int *i) {
    if (*i + 1 >= argc) { fprintf(stderr, "missing value for %s\n", argv[*i]); exit(2); }
    return strtol(argv[++*i], NULL, 10);
}

int main(int argc, char **argv) {
    long period_us = 10000, loops = 1000, prio = 50, load = 0, tick_us = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--period-us")) period_us = arg_long(argc, argv, &i);
        else if (!strcmp(argv[i], "--loops")) loops = arg_long(argc, argv, &i);
        else if (!strcmp(argv[i], "--priority")) prio = arg_long(argc, argv, &i);
        else if (!strcmp(argv[i], "--load")) load = arg_long(argc, argv, &i);
        else if (!strcmp(argv[i], "--cpu")) g_cpu = (int)arg_long(argc, argv, &i);
        else if (!strcmp(argv[i], "--tick-us")) tick_us = arg_long(argc, argv, &i);
        else { fprintf(stderr, "unknown option %s\n", argv[i]); return 2; }
    }

    if (tick_us > 0 && dl_set_tick_ns(tick_us * DL_US) != 0)
        fprintf(stderr, "rtprobe: could not set clock tick (QNX + root only)\n");

    pthread_t th[64];
    if (load > 64) load = 64;
    for (long i = 0; i < load; i++) pthread_create(&th[i], NULL, load_thread, NULL);

    if (g_cpu >= 0 && dl_pin_cpu(g_cpu) != 0) fprintf(stderr, "rtprobe: could not pin to CPU %d\n", g_cpu);

    dl_task t;
    if (dl_task_init(&t, "noise-probe", period_us * DL_US, loops) != 0) return 1;
    dl_task_priority(&t, (int)prio);
    if (!t.priority_applied)
        fprintf(stderr, "rtprobe: SCHED_FIFO priority %ld not applied (run as root)\n", prio);

    dl_start(&t);
    while (!dl_full(&t)) {
        dl_wait_next(&t);
        dl_mark_done(&t);
    }

    g_stop = 1;
    for (long i = 0; i < load; i++) pthread_join(th[i], NULL);

    dl_report_json(stdout, &t, 1, "rtprobe");
    dl_task_free(&t);
    return 0;
}
