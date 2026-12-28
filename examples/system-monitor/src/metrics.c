/* SPDX-FileCopyrightText: 2026 OpenDH Contributors
 * SPDX-License-Identifier: MIT
 */
#include "metrics.h"
#include <string.h>
#include <sys/statvfs.h>
#include <sys/utsname.h>

/* First eight fields only. Guest ticks are included in user/nice already. */
int cpu_delta(Ticks *last, const char *line)
{
    Ticks prev = *last, now = {0, 0};
    Count t[8] = {0}, total, idle;
    int i;
    if (sscanf(line, "cpu %llu %llu %llu %llu %llu %llu %llu %llu", t, t + 1, t + 2, t + 3, t + 4,
               t + 5, t + 6, t + 7) < 4) {
        *last = now;
        return -1;
    }
    for (i = 0; i < 8; ++i)
        now.total += t[i];
    now.idle = t[3] + t[4];
    *last = now;
    if (!prev.total || now.total <= prev.total || now.idle < prev.idle)
        return -1;
    total = now.total - prev.total;
    idle = now.idle - prev.idle;
    return idle > total ? -1 : (int)(100.0 * (total - idle) / total + .5);
}

Memory memory_info(FILE *file)
{
    Memory m = {0, -1, 0};
    char line[160], key[48];
    long n, free_kb = -1, cache = 0, buffers = 0, shared = 0;
    while (file && fgets(line, sizeof(line), file)) {
        if (sscanf(line, "%47s %ld", key, &n) != 2 || n < 0)
            continue;
        if (!strcmp(key, "MemTotal:"))
            m.total = n;
        if (!strcmp(key, "MemAvailable:"))
            m.available = n;
        if (!strcmp(key, "MemFree:"))
            free_kb = n;
        if (!strcmp(key, "Buffers:"))
            buffers = n;
        if (!strcmp(key, "Cached:"))
            cache = n;
        if (!strcmp(key, "Shmem:"))
            shared = n;
    }
    if (m.available < 0 && free_kb >= 0) {
        m.available = free_kb + buffers + (cache > shared ? cache - shared : 0);
        m.estimated = 1;
    }
    if (m.available < 0 || m.available > m.total)
        m.total = 0;
    return m;
}

static Disk space(const char *path)
{
    struct statvfs v;
    Disk disk = {0, 0};
    if (!statvfs(path, &v)) {
        double gib = v.f_frsize / 1073741824.0;
        disk.total = v.f_blocks * gib;
        disk.free = v.f_bavail * gib;
    }
    return disk;
}

static void environment(Metrics *m)
{
    struct utsname u;
    m->root = space("/");
    m->home = space("/home/meego");
    if (!uname(&u)) {
        snprintf(m->kernel, sizeof m->kernel, "%.12s %.40s", u.sysname, u.release);
        snprintf(m->machine, sizeof m->machine, "%s", u.machine);
    }
    for (m->zone = 0; m->zone < 8; ++m->zone) {
        char path[96];
        FILE *f;
        snprintf(path, sizeof path, "/sys/class/thermal/thermal_zone%u/temp", m->zone);
        f = fopen(path, "r");
        if (f) {
            int valid = fscanf(f, "%ld", &m->temperature) == 1;
            fclose(f);
            if (valid && m->temperature >= -50000 && m->temperature <= 200000)
                break;
        }
    }
}

void sample(Metrics *m, int slow)
{
    char line[256];
    FILE *f = fopen("/proc/stat", "r");
    m->cpu = cpu_delta(&m->previous, f && fgets(line, sizeof line, f) ? line : "");
    if (f)
        fclose(f);
    f = fopen("/proc/meminfo", "r");
    m->memory = memory_info(f);
    if (f)
        fclose(f);
    m->ram = m->memory.total
                 ? (int)(100.0 * (m->memory.total - m->memory.available) / m->memory.total + .5)
                 : -1;
    f = fopen("/proc/loadavg", "r");
    if (!f || fscanf(f, "%lf%lf%lf", m->load, m->load + 1, m->load + 2) != 3)
        m->load[0] = -1;
    if (f)
        fclose(f);
    f = fopen("/proc/uptime", "r");
    if (!f || fscanf(f, "%lf", &m->uptime) != 1)
        m->uptime = -1;
    if (f)
        fclose(f);
    f = fopen("/proc/self/status", "r");
    m->rss = -1;
    if (f) {
        while (fgets(line, sizeof line, f))
            if (sscanf(line, "VmRSS: %ld", &m->rss) == 1)
                break;
        fclose(f);
    }
    if (slow)
        environment(m);
}
