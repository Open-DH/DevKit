/* SPDX-FileCopyrightText: 2026 OpenDH Contributors
 * SPDX-License-Identifier: MIT
 */
#ifndef METRICS_H
#define METRICS_H
#include <stdio.h>

typedef unsigned long long Count;
typedef struct {
    Count total, idle;
} Ticks;
typedef struct {
    long total, available;
    int estimated;
} Memory;
typedef struct {
    double total, free;
} Disk;
typedef struct {
    Ticks previous;
    int cpu, ram;
    Memory memory;
    Disk root, home;
    double load[3], uptime;
    long rss, temperature;
    unsigned zone;
    char kernel[96], machine[66];
} Metrics;

int cpu_delta(Ticks *last, const char *line);
Memory memory_info(FILE *file);
void sample(Metrics *m, int slow);
#endif
