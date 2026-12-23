/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 OR MIT */
/*
 * odh_hardkeys.h - what a physical button means to an app, and the devices it arrives on.
 *
 * An app's window is override-redirect and full-screen, so the factory UI never stacks
 * above it and it never gets keyboard focus. When somebody presses a factory button, the
 * factory acts on it UNDER the app and the screen does not change: the app must notice
 * the press itself and get out of the way.
 *
 *   HK_KNOB   console knob: nudges 72/80/75/77, push 82, long push 69, rotation
 *   HK_WHEEL  steering-wheel media and voice: 59 (and 74/76 while held), mute 63,
 *             next 64, previous 65; Linux volume and mute codes 113-115
 *   HK_HOME   the HOME button, 37
 *   HK_NAV    every other key: a factory screen or source button
 *
 * HOME and NAV always leave the app (exit code 20). KNOB and WHEEL are the app's to use.
 * The "Hard Keys" and "Dial Encoders" evdev nodes are read, never grabbed.
 */
#ifndef ODH_HARDKEYS_H
#define ODH_HARDKEYS_H

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

enum { HK_NONE = 0, HK_KNOB = 1, HK_WHEEL = 2, HK_NAV = 3, HK_HOME = 4 };

#define HK_MAX_FD 4

static const int hk_knob_codes[] = { 72, 80, 75, 77, 82, 69 };
static const int hk_wheel_codes[] = { 59, 63, 64, 65, 74, 76, 113, 114, 115 };
static const int hk_home_code = 37;

static inline int hk_class(int code)
{
    size_t i;
    if (code == hk_home_code) return HK_HOME;
    for (i = 0; i < sizeof(hk_knob_codes) / sizeof(hk_knob_codes[0]); i++)
        if (code == hk_knob_codes[i]) return HK_KNOB;
    for (i = 0; i < sizeof(hk_wheel_codes) / sizeof(hk_wheel_codes[0]); i++)
        if (code == hk_wheel_codes[i]) return HK_WHEEL;
    return code > 0 ? HK_NAV : HK_NONE;
}

static inline const char *hk_name(int cls)
{
    switch (cls) {
    case HK_KNOB: return "knob";
    case HK_WHEEL: return "wheel";
    case HK_NAV: return "factory button";
    case HK_HOME: return "HOME";
    default: return "none";
    }
}

typedef struct { int fd[HK_MAX_FD], nfd; } hk_watch;

struct hk_input_event { struct timeval tv; unsigned short type, code; int value; };

/* Open the button and dial nodes by name, read-only. */
static inline void hk_open(hk_watch *w, FILE *log)
{
    int i;
    memset(w, 0, sizeof(*w));
    for (i = 0; i < 16 && w->nfd < HK_MAX_FD; i++) {
        char path[96], name[128];
        FILE *f;
        snprintf(path, sizeof(path), "/sys/class/input/event%d/device/name", i);
        f = fopen(path, "r");
        if (!f) continue;
        name[0] = 0;
        if (!fgets(name, sizeof(name), f)) name[0] = 0;
        fclose(f);
        if (strstr(name, "Hard Keys") || strstr(name, "Dial Encoders")) {
            int fd;
            snprintf(path, sizeof(path), "/dev/input/event%d", i);
            fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
            if (log) fprintf(log, "hardkeys: %s (%.*s) %s\n", path, (int)strcspn(name, "\n"),
                             name, fd >= 0 ? "open" : strerror(errno));
            if (fd >= 0) w->fd[w->nfd++] = fd;
        }
    }
}

static inline void hk_close(hk_watch *w)
{
    int i;
    for (i = 0; i < w->nfd; i++) close(w->fd[i]);
    w->nfd = 0;
}

#endif
