/* SPDX-FileCopyrightText: 2026 OpenDH Contributors
 * SPDX-License-Identifier: MIT
 */
#include "metrics.h"
#include <assert.h>
#include <string.h>

static Memory parse(char *input)
{
    FILE *f = fmemopen(input, strlen(input), "r");
    Memory result = memory_info(f);
    fclose(f);
    return result;
}

int main(void)
{
    Ticks ticks = {0, 0};
    Memory m;
    assert(cpu_delta(&ticks, "cpu 100 0 0 0") == -1);
    assert(cpu_delta(&ticks, "cpu 110 0 10 70 10 0 0 0 9 1") == 20);
    assert(cpu_delta(&ticks, "cpu 110 0 10 70 10") == -1);
    assert(cpu_delta(&ticks, "cpu 1 0 0 1") == -1);
    assert(cpu_delta(&ticks, "cpu 2 0 0 1") == 100);
    assert(cpu_delta(&ticks, "cpu 2 0 0 2") == 0);
    assert(cpu_delta(&ticks, "") == -1);
    assert(cpu_delta(&ticks, "cpu 12 0 0 2") == -1);
    m = parse("MemTotal: 1000 kB\nMemFree: 25 kB\nMemAvailable: 200 kB\n");
    assert(m.total == 1000 && m.available == 200 && !m.estimated);
    m = parse("Cached: 350 kB\nShmem: 25 kB\nMemTotal: 500 kB\nMemFree: 30 kB\nBuffers: 5 "
              "kB\nSwapCached: 20 kB\n");
    assert(m.total == 500 && m.available == 360 && m.estimated);
    assert(!parse("MemTotal: 10 kB\n").total);
    assert(!parse("MemTotal: 10 kB\nMemAvailable: 30 kB\n").total);
    assert(!memory_info(NULL).total);
    puts("CPU and memory tests passed");
    return 0;
}
