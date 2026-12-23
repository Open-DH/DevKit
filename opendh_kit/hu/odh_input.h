/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 OR MIT */
/*
 * odh_input.h - physical-button client for OpenDH apps (key events, opendh_kit/README.md).
 *
 * One call per loop tick gives the app the next button, whichever way it reaches us:
 *   1. the key-event socket /tmp/opendh/keys, when a program that publishes it runs
 *      (subscription re-sent every 3 s, so a restarted publisher picks us up again).
 *      While our last SUB reached it, it is the ONLY source: the publisher reads the
 *      same nodes, so the other one would deliver every press twice;
 *   2. otherwise the passive MICOM evdev nodes (found by name, never grabbed): they
 *      carry every press while nobody grabs them.
 * Never grabs. HOME and factory buttons are always delivered; knob events only while
 * /tmp/opendh/foreground names this app (or no foreground file exists: no registry).
 *
 *   odh_input in;
 *   odh_input_open(&in, "hello", stdout);
 *   odh_key k;
 *   while (odh_input_poll(&in, &k)) { if (odh_app_key(&app, k.cls, k.code)) ... }
 *   odh_input_close(&in);
 */
#ifndef ODH_INPUT_H
#define ODH_INPUT_H

#include <stdio.h>
#include "odh_hardkeys.h"

#define ODH_INPUT_RESUB_S 3.0

typedef struct {
    int cls;          /* HK_KNOB, HK_WHEEL, HK_NAV, HK_HOME */
    int code;         /* evdev code */
    int value;        /* 1 press (evdev gives presses only), 0 release, 2 repeat;
                         a dial turn: signed detents, code = its REL axis */
    char source[8];   /* "socket", "evdev" */
} odh_key;

typedef struct {
    char id[32];
    FILE *log;
    hk_watch ev;          /* passive evdev only */
    int fd;               /* our subscriber socket, -1 if none */
    char path[96];
    double next_sub;
    int socket_up;        /* our last SUB reached a publisher: it is the only source */
    unsigned long last_seq, gaps, events;
    int fg_cache, fg_checked_ms;
} odh_input;

int odh_input_open(odh_input *in, const char *app_id, FILE *log);
/* 1 and *k filled when a button arrived since the last call; 0 when none. Call until 0. */
int odh_input_poll(odh_input *in, odh_key *k);
/* 1 when /tmp/opendh/foreground names this app or does not exist. */
int odh_input_foreground(odh_input *in);
void odh_input_close(odh_input *in);
/* Parse one ODHK1 datagram; 0 on success (exposed for tests). */
int odh_input_parse(const char *line, unsigned long *seq, char *source, size_t ns, int *code, int *value,
                    int *cls);

#endif
