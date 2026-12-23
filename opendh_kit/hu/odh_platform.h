/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 OR MIT */
/* odh_platform.h - the head unit's screen, buttons and shared paths. */
#ifndef ODH_PLATFORM_H
#define ODH_PLATFORM_H

/* The X root is two panels high; the front panel is the upper half. The factory draws a
 * status strip over the top ODH_DISPLAY_OSD_H pixels. */
#define ODH_DISPLAY_ROOT_W 1280
#define ODH_DISPLAY_ROOT_H 1440
#define ODH_DISPLAY_PANEL_W 1280
#define ODH_DISPLAY_PANEL_H 720
#define ODH_DISPLAY_OSD_H 93
#define ODH_DISPLAY_FRONT_X 0
#define ODH_DISPLAY_FRONT_Y 93
#define ODH_DISPLAY_FRONT_R 1280
#define ODH_DISPLAY_FRONT_B 720
#define ODH_DISPLAY_CAMERA_WINDOW "AppCamera"

/* evdev key codes of the console knob, HOME and the steering wheel. */
#define ODH_KEYS_NUDGE_UP 72
#define ODH_KEYS_NUDGE_DOWN 80
#define ODH_KEYS_NUDGE_LEFT 75
#define ODH_KEYS_NUDGE_RIGHT 77
#define ODH_KEYS_PUSH 82
#define ODH_KEYS_LONG_PUSH 69
#define ODH_KEYS_HOME 37

#define ODH_PATHS_KEY_SOCKET "/tmp/opendh/keys"
#define ODH_PATHS_FOREGROUND "/tmp/opendh/foreground"

#endif
