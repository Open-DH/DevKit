/* SPDX-FileCopyrightText: 2026 OpenDH Contributors
 * SPDX-License-Identifier: MIT-0
 * Unit reference. The app owns the pages. App Kit owns lifecycle and input.
 */
#define _GNU_SOURCE
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <X11/Xlib.h>
#include <X11/Xft/Xft.h>
#include "odh_app.h"
#include "odh_guard.h"
#include "odh_input.h"
#include "odh_ui.h"

#define APP_ID "@ID@"
#define APP_WINDOW "OpenDH @NAME@"
typedef struct {
    Display *dpy;
    Window win;
    GC gc;
    int page, dirty;
} App;

static const struct {
    const char *label, *from, *to;
    int values[4];
    double factor, offset;
} pages[] = {{"Speed", "mph", "km/h", {25, 40, 55, 70}, 1.609344, 0},
             {"Distance", "mi", "km", {5, 10, 50, 100}, 1.609344, 0},
             {"Temperature", "F", "C", {32, 50, 68, 86}, 5.0 / 9, -32}};

static void box(App *a, int x, int y, int w, int h, odh_rgb c)
{
    XSetForeground(a->dpy, a->gc, odh_ui_pixel(c));
    XFillRectangle(a->dpy, a->win, a->gc, x, y, w, h);
}

static void draw_text(App *a, const char *s, const char *family, int px, int x, int baseline, odh_rgb c)
{
    int scr = DefaultScreen(a->dpy);
    char pat[96];
    XRenderColor rc = {(unsigned short)(c.r * 257), (unsigned short)(c.g * 257),
                       (unsigned short)(c.b * 257), 0xffff};
    XftColor col;
    XftDraw *d;
    XftFont *f;
    snprintf(pat, sizeof(pat), "%s:pixelsize=%d", family, px);
    f = XftFontOpenName(a->dpy, scr, pat);
    d = XftDrawCreate(a->dpy, a->win, DefaultVisual(a->dpy, scr), DefaultColormap(a->dpy, scr));
    if (f && d &&
        XftColorAllocValue(a->dpy, DefaultVisual(a->dpy, scr), DefaultColormap(a->dpy, scr), &rc, &col)) {
        XftDrawString8(d, &col, f, x, baseline, (const FcChar8 *)s, (int)strlen(s));
        XftColorFree(a->dpy, DefaultVisual(a->dpy, scr), DefaultColormap(a->dpy, scr), &col);
    }
    if (d)
        XftDrawDestroy(d);
    if (f)
        XftFontClose(a->dpy, f);
}

static void draw(App *a)
{
    int i;
    box(a, 0, 0, ODH_UI_W, ODH_UI_H, ODH_UI_BG);
    draw_text(a, APP_WINDOW, ODH_UI_FONT_BOLD, 36, 44, 157, ODH_UI_TEXT);
    box(a, 1080, 108, 156, 68, ODH_UI_CARD);
    draw_text(a, "Back", ODH_UI_FONT_REGULAR, 30, 1120, 154, ODH_UI_TEXT);
    for (i = 0; i < 3; i++) {
        int x = 44 + 400 * i;
        box(a, x, 195, 392, 85, ODH_UI_CARD);
        draw_text(a, pages[i].label, ODH_UI_FONT_BOLD, 33, x + 36, 249,
                  i == a->page ? ODH_UI_ACCENT_HI : ODH_UI_TEXT);
        if (i == a->page)
            box(a, x, 273, 392, 7, ODH_UI_ACCENT);
    }
    for (i = 0; i < 4; i++) {
        char line[48];
        int n = pages[a->page].values[i], y = 351 + 80 * i;
        double value = (n + pages[a->page].offset) * pages[a->page].factor;
        snprintf(line, sizeof line, "%d  %s", n, pages[a->page].from);
        draw_text(a, line, ODH_UI_FONT_REGULAR, 39, 110, y, ODH_UI_TEXT);
        draw_text(a, "=", ODH_UI_FONT_REGULAR, 34, 555, y, ODH_UI_TEXT_DIM);
        snprintf(line, sizeof line, "%.1f  %s", value, pages[a->page].to);
        draw_text(a, line, ODH_UI_FONT_BOLD, 39, 762, y, ODH_UI_ACCENT_HI);
        box(a, 44, y + 23, 1192, 2, ODH_UI_BORDER);
    }
    draw_text(a, "Turn or tap to choose units     /     Push to go back", ODH_UI_FONT_REGULAR, 26, 44,
              682, ODH_UI_TEXT_DIM);
    XFlush(a->dpy);
    a->dirty = 0;
}

static void on_key(App *a, odh_app *app, const odh_key *k)
{
    if (k->cls != HK_KNOB)
        return;
    if (k->code == 82 || k->code == 69) {
        odh_app_leave(app, ODH_LEAVE_BACK, "push");
        return;
    }
    int step = k->code < 16 ? k->value : (k->code == 77 || k->code == 80) ? 1 : -1;
    a->page = (a->page + 3 + step % 3) % 3;
    a->dirty = 1;
}

static void tap(App *a, odh_app *app, int x, int y)
{
    if (x >= 1080 && x < 1236 && y >= 108 && y < 176)
        odh_app_leave(app, ODH_LEAVE_BACK, "tap");
    if (x >= 44 && x < 1236 && y >= 195 && y < 280 && (x - 44) % 400 < 392) {
        a->page = (x - 44) / 400;
        a->dirty = 1;
    }
}

int main(void)
{
    odh_app app;
    odh_guard guard;
    odh_input in;
    App a;
    XSetWindowAttributes swa;
    double next_check = 0;

    if (odh_app_init(&app, APP_ID, ODH_APP_SINGLE | ODH_APP_PDEATHSIG, stdout) != 0)
        return ODH_EXIT_ERROR;
    memset(&a, 0, sizeof(a));
    XInitThreads();
    a.dpy = XOpenDisplay(NULL);
    if (!a.dpy) {
        odh_app_leave(&app, ODH_LEAVE_ERROR, "no X display");
        return odh_app_finish(&app);
    }
    if (odh_guard_camera_up(a.dpy)) {
        odh_app_leave(&app, ODH_LEAVE_CAMERA, "camera up at start");
        XCloseDisplay(a.dpy);
        return odh_app_finish(&app);
    }
    memset(&swa, 0, sizeof(swa));
    swa.override_redirect = True;
    swa.background_pixel = odh_ui_pixel(ODH_UI_BG);
    swa.event_mask = ExposureMask | ButtonPressMask | StructureNotifyMask;
    a.win =
        XCreateWindow(a.dpy, DefaultRootWindow(a.dpy), 0, 0, ODH_UI_W, ODH_UI_H, 0, CopyFromParent,
                      InputOutput, CopyFromParent, CWOverrideRedirect | CWBackPixel | CWEventMask, &swa);
    XStoreName(a.dpy, a.win, APP_WINDOW);
    a.gc = XCreateGC(a.dpy, a.win, 0, NULL);
    XMapRaised(a.dpy, a.win);
    XSync(a.dpy, False);
    odh_guard_init(&guard, a.dpy, a.win);
    odh_input_open(&in, APP_ID, stdout);
    a.dirty = 1;

    while (!odh_app_should_stop(&app)) {
        struct pollfd p = {ConnectionNumber(a.dpy), POLLIN, 0};
        odh_key k;
        int recheck = 0;
        poll(&p, 1, a.dirty ? 0 : 50);
        while (XPending(a.dpy)) {
            XEvent ev;
            XNextEvent(a.dpy, &ev);
            if (odh_guard_event(&guard, &ev))
                recheck = 1;
            if (ev.type == Expose)
                a.dirty = 1;
            if (ev.type == ButtonPress)
                tap(&a, &app, ev.xbutton.x, ev.xbutton.y);
        }
        while (!app.reason && odh_input_poll(&in, &k))
            if (!odh_app_key(&app, k.cls, k.code))
                on_key(&a, &app, &k);
        if (app.reason)
            break;
        if (recheck || odh_ui_now() >= next_check) {
            char detail[96];
            int v = odh_guard_check(&guard, detail, sizeof(detail));
            next_check = odh_ui_now() + 1.0;
            if (v != ODH_GUARD_OK) {
                odh_app_leave(&app, odh_guard_name(v), detail);
                break;
            }
        }
        if (a.dirty)
            draw(&a);
    }

    odh_app_hide(&app, NULL, NULL, a.dpy, a.win);
    odh_input_close(&in);
    XFreeGC(a.dpy, a.gc);
    XDestroyWindow(a.dpy, a.win);
    XCloseDisplay(a.dpy);
    return odh_app_finish(&app);
}
