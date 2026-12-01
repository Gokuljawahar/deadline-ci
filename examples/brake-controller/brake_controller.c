/*
 * brake-controller — demo application for deadline-ci.
 *
 * A tiny model of an anti-lock brake ECU:
 *   - controller  (prio 50, every 5 ms): asks the wheel-speed sensor service for a
 *                 reading, computes the brake command, must finish before the next cycle.
 *   - logger      (prio 10, every 50 ms): best-effort diagnostics that burns 8 ms of CPU.
 *   - sensor svc  : on QNX this is a separate server thread reached with native
 *                 message passing (MsgSend/MsgReceive/MsgReply). Thanks to QNX priority
 *                 inheritance the server runs at the controller's priority while serving it.
 *                 On Linux (for local smoke tests) it is a plain function call.
 *
 * All threads are pinned to one CPU so priorities decide who runs.
 *
 *   brake_controller [--duration-s 10]
 *
 * Output: deadline-ci/1 JSON with one entry per task on stdout.
 */
#include "deadline.h"
#include "config.h"

static volatile int g_stop;

/* ------------------------------------------------------------------ sensor service */

#ifdef __QNX__
#include <sys/neutrino.h>

enum { SENSOR_READ = 1, SENSOR_QUIT = 2 };
typedef struct { uint16_t type; } sensor_req;
typedef struct { int32_t wheel_speed_mm_s; } sensor_reply;

static int g_chid = -1;
static __thread int t_coid = -1; /* one connection per client thread */

static void *sensor_server(void *arg) {
    (void)arg;
    dl_pin_cpu(APP_CPU);
    dl_name_thread("sensor-server");
    int32_t speed = 27000; /* ~97 km/h */
    for (;;) {
        sensor_req req;
        int rcvid = MsgReceive(g_chid, &req, sizeof req, NULL);
        if (rcvid <= 0) continue; /* pulse or error */
        if (req.type == SENSOR_QUIT) { MsgReply(rcvid, EOK, NULL, 0); break; }
        speed -= 3; /* decelerating */
        sensor_reply rep = { speed };
        MsgReply(rcvid, EOK, &rep, sizeof rep);
    }
    return NULL;
}

static int sensor_connect(void) {
    t_coid = ConnectAttach(0, 0, g_chid, _NTO_SIDE_CHANNEL, 0);
    return t_coid == -1 ? -1 : 0;
}

static int32_t read_wheel_speed(void) {
    sensor_req req = { SENSOR_READ };
    sensor_reply rep = { 0 };
    if (MsgSend(t_coid, &req, sizeof req, &rep, sizeof rep) == -1) return -1;
    return rep.wheel_speed_mm_s;
}

static void sensor_stop(void) {
    if (t_coid == -1) sensor_connect();
    sensor_req req = { SENSOR_QUIT };
    MsgSend(t_coid, &req, sizeof req, NULL, 0);
}
#else
static int32_t g_speed = 27000;
static int sensor_connect(void) { return 0; }
static int32_t read_wheel_speed(void) { return g_speed -= 3; }
static void sensor_stop(void) {}
#endif

/* ------------------------------------------------------------------ tasks */

static dl_task g_tasks[2]; /* [0] controller, [1] logger */

static void *controller(void *arg) {
    (void)arg;
    dl_task *t = &g_tasks[0];
    dl_pin_cpu(APP_CPU);
    dl_task_priority(t, CONTROLLER_PRIORITY);
    if (sensor_connect() != 0) { fprintf(stderr, "controller: cannot reach sensor service\n"); return NULL; }

    volatile int32_t brake_cmd = 0;
    dl_start(t);
    while (!g_stop && !dl_full(t)) {
        dl_wait_next(t);
        int32_t v = read_wheel_speed();
        dl_spin(CONTROL_WORK_US * DL_US); /* control law */
        brake_cmd = v > 0 ? v / 100 : 0;
        dl_mark_done(t);
    }
    (void)brake_cmd;
    return NULL;
}

static void *logger(void *arg) {
    (void)arg;
    dl_task *t = &g_tasks[1];
    dl_pin_cpu(APP_CPU);
    dl_task_priority(t, LOGGER_PRIORITY);
    dl_start(t);
    while (!g_stop && !dl_full(t)) {
        dl_wait_next(t);
        dl_spin(LOGGER_BURST_US * DL_US); /* format + flush diagnostics */
        dl_mark_done(t);
    }
    return NULL;
}

/* ------------------------------------------------------------------ main */

int main(int argc, char **argv) {
    long duration_s = 10;
    dl_name_thread("main");
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--duration-s") && i + 1 < argc) duration_s = strtol(argv[++i], NULL, 10);
        else { fprintf(stderr, "usage: %s [--duration-s N]\n", argv[0]); return 2; }
    }

    long ctl_cap = duration_s * 1000000L / CONTROLLER_PERIOD_US + 16;
    long log_cap = duration_s * 1000000L / LOGGER_PERIOD_US + 16;
    dl_task_init(&g_tasks[0], "controller", CONTROLLER_PERIOD_US * DL_US, ctl_cap);
    dl_task_init(&g_tasks[1], "logger", LOGGER_PERIOD_US * DL_US, log_cap);

    pthread_t srv, ctl, lg;
#ifdef __QNX__
    g_chid = ChannelCreate(0);
    if (g_chid == -1) { perror("ChannelCreate"); return 1; }
    pthread_create(&srv, NULL, sensor_server, NULL);
#else
    (void)srv;
#endif
    pthread_create(&ctl, NULL, controller, NULL);
    pthread_create(&lg, NULL, logger, NULL);

    struct timespec run = { duration_s, 0 };
    nanosleep(&run, NULL);
    g_stop = 1;
    pthread_join(ctl, NULL);
    pthread_join(lg, NULL);
    sensor_stop();
#ifdef __QNX__
    pthread_join(srv, NULL);
#endif

    for (int i = 0; i < 2; i++)
        if (!g_tasks[i].priority_applied)
            fprintf(stderr, "brake_controller: priority for %s not applied (run as root)\n", g_tasks[i].name);

    dl_report_json(stdout, g_tasks, 2, "brake-controller");
    dl_task_free(&g_tasks[0]);
    dl_task_free(&g_tasks[1]);
    return 0;
}
