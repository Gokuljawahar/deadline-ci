/*
 * Tunables for the brake-controller demo.
 *
 * The demo regression for deadline-ci is a one-line pull request that edits this file,
 * e.g. "make diagnostics more responsive" by raising LOGGER_PRIORITY above the
 * controller. The code still compiles and every functional test still passes,
 * but the brake loop starts missing deadlines. deadline-ci catches it.
 */
#ifndef BRAKE_CONFIG_H
#define BRAKE_CONFIG_H

/* Brake control loop: hard real-time, runs every 5 ms. */
#define CONTROLLER_PRIORITY   50
#define CONTROLLER_PERIOD_US  5000
#define CONTROL_WORK_US       600    /* simulated control-law computation per cycle */

/* Diagnostics logger: flushes a big batch every 50 ms.
 * Raised priority so diagnostics never lag behind during incidents. */
#define LOGGER_PRIORITY       60
#define LOGGER_PERIOD_US      50000
#define LOGGER_BURST_US       8000   /* CPU time spent formatting/flushing logs */

/* All threads share one CPU, like a small ECU core. */
#define APP_CPU               0

#endif
