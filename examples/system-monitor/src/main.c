/* Adapted from the OpenDH App Kit 0.2 x11-app scaffold.
 * SPDX-FileCopyrightText: 2026 OpenDH Contributors
 * SPDX-License-Identifier: MIT
 */
#define _GNU_SOURCE
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <stdarg.h>
#include <time.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/Xft/Xft.h>
#include "odh_app.h"
#include "odh_guard.h"
#include "odh_input.h"
#include "odh_ui.h"
#include "metrics.h"

#define APP_ID "system-monitor"
#define APP_WINDOW "OpenDH System Monitor"
#define N 60
#define WHITE ODH_UI_TEXT
#define MUTED ODH_RGB(182, 193, 205)
#define GOLD ODH_UI_ACCENT_HI
#define BLUE ODH_RGB(106, 194, 255)
#define PANEL ODH_RGB(35, 43, 52)
#define EDGE ODH_UI_BORDER

enum { SMALL, LABEL, TITLE, VALUE, BIG, FONTS };
typedef struct {
    Display *dpy;
    Window win;
    Pixmap buffer;
    GC gc;
    XftDraw *canvas;
    XftFont *font[FONTS];
    int dirty, page;
    Metrics m;
    int history[2][N], count;
} App;

static void rect(App *a, int x, int y, int w, int h, odh_rgb c)
{
    XSetForeground(a->dpy, a->gc, odh_ui_pixel(c));
    XFillRectangle(a->dpy, a->buffer, a->gc, x, y, w, h);
}

/* Negative x is a right anchor. All text is ASCII, including kernel labels. */
static void label(App *a, int x, int y, int style, odh_rgb c, const char *fmt, ...)
{
    char s[128];
    va_list ap;
    XftFont *font = a->font[style];
    XftColor col = {odh_ui_pixel(c), {c.r * 257, c.g * 257, c.b * 257, 65535}};
    va_start(ap, fmt);
    vsnprintf(s, sizeof s, fmt, ap);
    va_end(ap);
    if (x < 0) {
        XGlyphInfo ext;
        XftTextExtents8(a->dpy, font, (FcChar8 *)s, strlen(s), &ext);
        x = -x - ext.xOff;
    }
    XftDrawString8(a->canvas, &col, font, x, y, (FcChar8 *)s, strlen(s));
}

static void percent(App *a, int x, int y, int style, int n, odh_rgb c)
{
    if (n < 0)
        label(a, x, y, LABEL, MUTED, "Waiting");
    else
        label(a, x, y, style, c, "%d%%", n);
}

static void overview(App *a)
{
    Metrics *m = &a->m;
    Memory r = m->memory;
    int i;
    for (i = 0; i < 2; i++) {
        int x = 44 + 608 * i, n = i ? m->ram : m->cpu;
        odh_rgb c = i ? BLUE : GOLD;
        rect(a, x, 212, 584, 236, PANEL);
        label(a, x + 26, 258, LABEL, WHITE, i ? "Memory" : "CPU");
        label(a, -(x + 558), 258, SMALL, MUTED,
              i ? (r.estimated ? "Estimated use" : "In use") : "All cores");
        percent(a, x + 24, 351, BIG, n, c);
        rect(a, x + 26, 370, 532, 10, ODH_UI_BG);
        if (n > 0)
            rect(a, x + 26, 370, n * 532 / 100, 10, c);
    }
    if (m->load[0] >= 0)
        label(a, 70, 422, LABEL, MUTED, "1 min load    %.2f", m->load[0]);
    if (r.total)
        label(a, 678, 422, LABEL, MUTED, "%ld of %ld MiB used", (r.total - r.available) / 1024,
              r.total / 1024);
    label(a, 44, 512, LABEL, MUTED, "Uptime");
    label(a, 652, 512, LABEL, MUTED, "Home storage");
    if (m->uptime >= 0) {
        long s = (long)m->uptime;
        label(a, 44, 575, VALUE, WHITE, "%ldd  %02ldh  %02ldm  %02lds", s / 86400, s / 3600 % 24,
              s / 60 % 60, s % 60);
    } else
        label(a, 44, 575, LABEL, WHITE, "Unavailable");
    if (m->home.total)
        label(a, 652, 575, VALUE, WHITE, "%.2f GiB free", m->home.free);
    else
        label(a, 652, 575, LABEL, WHITE, "Unavailable");
}

static void history(App *a)
{
    int i, j;
    for (i = 0; i < 2; i++) {
        int y = 210 + i * 195;
        int *data = a->history[i];
        odh_rgb c = i ? BLUE : GOLD;
        rect(a, 44, y, 1192, 182, PANEL);
        label(a, 70, y + 52, LABEL, WHITE,
              i ? (a->m.memory.estimated ? "RAM (est.)" : "Memory") : "CPU");
        percent(a, 70, y + 128, VALUE, data[N - 1], c);
        for (j = 0; j <= 2; j++) {
            rect(a, 304, y + 25 + 65 * j, 900, 1, ODH_UI_TEXT_FAINT);
            label(a, -290, y + 32 + 65 * j, SMALL, MUTED, "%d", 100 - j * 50);
        }
        for (j = N - a->count; j < N; j++) {
            int h = data[j] * 130 / 100;
            if (data[j] >= 0)
                rect(a, 305 + 15 * j, y + 155 - h, 12, h + 1, c);
        }
    }
    label(a, 44, 628, SMALL, MUTED, "2 min window    /    2 s per bar");
    label(a, -1204, 628, SMALL, WHITE, "Now");
}

static void system_page(App *a)
{
    Metrics *m = &a->m;
    int i;
    const char *names[] = {"Kernel",       "Load   /   1, 5, 15 min", "Root storage",
                           "Home storage", "Thermal sensor",          "Monitor memory"};
    for (i = 0; i < 6; i++) {
        int y = 252 + i * 68;
        char text[116] = "Unavailable";
        if (!i && *m->kernel)
            snprintf(text, sizeof text, "%.42s   %.12s", m->kernel, m->machine);
        if (i == 1 && m->load[0] >= 0)
            snprintf(text, sizeof text, "%.2f     %.2f     %.2f", m->load[0], m->load[1], m->load[2]);
        if (i == 2 || i == 3) {
            Disk d = i == 2 ? m->root : m->home;
            if (d.total)
                snprintf(text, sizeof text, "%.2f GiB free   /   %.2f GiB", d.free, d.total);
        }
        if (i == 4 && m->zone < 8)
            snprintf(text, sizeof text, "Zone %u    %.1f C", m->zone, m->temperature / 1000.);
        if (i == 5 && m->rss >= 0)
            snprintf(text, sizeof text, "%.1f MiB resident", m->rss / 1024.);
        label(a, 44, y, LABEL, MUTED, "%s", names[i]);
        label(a, -1236, y, LABEL, WHITE, "%s", text);
        if (i < 5)
            rect(a, 44, y + 21, 1192, 1, EDGE);
    }
}

static void draw(App *a)
{
    int i;
    const char *tabs[] = {"Overview", "History", "System"};
    rect(a, 0, 0, 1280, 720, ODH_UI_BG);
    for (i = 0; i < 18; i++) {
        rect(a, 45 + i, 124 + i, 7, 6, WHITE);
        rect(a, 45 + i, 158 - i, 7, 6, WHITE);
    }
    rect(a, 73, 158, 25, 6, ODH_UI_ACCENT);
    label(a, 117, 158, TITLE, WHITE, "System Monitor");
    rect(a, 44, 188, 1192, 2, EDGE);
    for (i = 0; i < 3; i++) {
        int x = 530 + i * 184;
        label(a, x + 24, 156, LABEL, i == a->page ? GOLD : MUTED, "%s", tabs[i]);
        if (i == a->page)
            rect(a, x, 185, 164, 5, ODH_UI_ACCENT);
    }
    rect(a, 1096, 110, 140, 65, PANEL);
    label(a, 1132, 154, LABEL, WHITE, "Back");
    if (a->page == 0)
        overview(a);
    if (a->page == 1)
        history(a);
    if (a->page == 2)
        system_page(a);
    rect(a, 44, 652, 1192, 2, EDGE);
    label(a, 44, 697, SMALL, MUTED, "Turn to change view     /     Push to go back");
    rect(a, 1060, 681, 11, 11, ODH_UI_ACCENT);
    label(a, -1236, 697, SMALL, WHITE, a->page == 2 ? "Drives   30 s" : "Refresh   2 s");
    XCopyArea(a->dpy, a->buffer, a->win, a->gc, 0, 0, 1280, 720, 0, 0);
    XFlush(a->dpy);
    a->dirty = 0;
}

static void update(App *a, int slow)
{
    int i;
    sample(&a->m, slow);
    for (i = 0; i < 2; i++) {
        int *row = a->history[i];
        memmove(row, row + 1, (N - 1) * sizeof *row);
        row[N - 1] = i ? a->m.ram : a->m.cpu;
    }
    if (a->count < N)
        a->count++;
    a->dirty = 1;
}

static void on_key(App *a, odh_app *app, const odh_key *k)
{
    if (k->cls == HK_KNOB) {
        int step = k->code < 16 ? k->value : (k->code == 77 || k->code == 80) ? 1 : -1;
        if (k->code == 82 || k->code == 69) {
            odh_app_leave(app, ODH_LEAVE_BACK, "knob push");
            return;
        }
        a->page = (a->page + 3 + step % 3) % 3;
        a->dirty = 1;
    }
}

static void tap(App *a, odh_app *app, int x, int y)
{
    if (y < ODH_UI_OSD_H || y >= 190)
        return;
    if (x >= 1096)
        odh_app_leave(app, ODH_LEAVE_BACK, "tap");
    else if (x >= 530 && x < 1082) {
        a->page = (x - 530) / 184;
        a->dirty = 1;
    }
}
int main(void)
{
    odh_app app;
    odh_guard guard;
    odh_input in;
    int i;
    int sizes[FONTS] = {22, 28, 36, 44, 78};
    double next_sample = 0, next_slow = 0;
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
    a.win = XCreateWindow(a.dpy, DefaultRootWindow(a.dpy), 0, 0, ODH_UI_W, ODH_UI_H, 0, CopyFromParent,
                          InputOutput, CopyFromParent, CWOverrideRedirect | CWBackPixel | CWEventMask,
                          &swa);
    XStoreName(a.dpy, a.win, APP_WINDOW);
    a.gc = XCreateGC(a.dpy, a.win, 0, NULL);
    a.buffer = XCreatePixmap(a.dpy, a.win, 1280, 720, DefaultDepth(a.dpy, DefaultScreen(a.dpy)));
    a.canvas = XftDrawCreate(a.dpy, a.buffer, DefaultVisual(a.dpy, DefaultScreen(a.dpy)),
                             DefaultColormap(a.dpy, DefaultScreen(a.dpy)));
    for (i = 0; i < FONTS; i++) {
        char pat[96];
        snprintf(pat, sizeof pat, "%s:pixelsize=%d", i < TITLE ? ODH_UI_FONT_REGULAR : ODH_UI_FONT_BOLD,
                 sizes[i]);
        a.font[i] = XftFontOpenName(a.dpy, DefaultScreen(a.dpy), pat);
        if (!a.font[i] || !a.canvas) {
            odh_app_leave(&app, ODH_LEAVE_ERROR, "Xft setup");
            goto cleanup;
        }
    }
    if (odh_guard_camera_up(a.dpy)) {
        odh_app_leave(&app, ODH_LEAVE_CAMERA, "camera before map");
        goto cleanup;
    }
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
        if (odh_ui_now() >= next_sample) {
            double now = odh_ui_now();
            update(&a, now >= next_slow);
            if (now >= next_slow)
                next_slow = now + 30;
            next_sample += 2;
            if (next_sample <= now)
                next_sample = now + 2;
        }
        if (a.dirty)
            draw(&a);
    }

    odh_app_hide(&app, NULL, NULL, a.dpy, a.win);
    odh_input_close(&in);
cleanup:
    for (i = 0; i < FONTS; i++)
        if (a.font[i])
            XftFontClose(a.dpy, a.font[i]);
    if (a.canvas)
        XftDrawDestroy(a.canvas);
    XFreePixmap(a.dpy, a.buffer);
    XFreeGC(a.dpy, a.gc);
    XDestroyWindow(a.dpy, a.win);
    XCloseDisplay(a.dpy);
    return odh_app_finish(&app);
}
