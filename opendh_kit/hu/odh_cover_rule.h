/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 OR MIT */
/* odh_cover_rule.h - is this window a factory screen that took over the front panel?
 *
 * What can be seen on the screen: the factory draws a status strip over the top of every
 * window, so a strip alone is not a takeover, and its dialogs and pop-ups leave most of our
 * picture visible. Its full screens leave nothing. So: work out how much of the area below the
 * strip the window hides, and call it a takeover when practically nothing is left. The camera
 * window always wins, whatever its size; callers check it separately. */
#ifndef ODH_COVER_RULE_H
#define ODH_COVER_RULE_H
#include <X11/Xlib.h>
#include "odh_platform.h"

#define ODH_TAKEOVER_PERCENT 98

/* Length of the part that [a, a+alen) and [b, b+blen) share. */
static int odh_shared(int a, int alen, int b, int blen)
{
    int from = a > b ? a : b;
    int to = a + alen < b + blen ? a + alen : b + blen;
    return to > from ? to - from : 0;
}

static int odh_front_takeover(const XWindowAttributes *a)
{
    int w = ODH_DISPLAY_FRONT_R - ODH_DISPLAY_FRONT_X, h = ODH_DISPLAY_FRONT_B - ODH_DISPLAY_FRONT_Y;
    long hidden = (long)odh_shared(a->x, a->width, ODH_DISPLAY_FRONT_X, w) *
                  odh_shared(a->y, a->height, ODH_DISPLAY_FRONT_Y, h);
    return hidden * 100 >= (long)w * h * ODH_TAKEOVER_PERCENT;
}
#endif
