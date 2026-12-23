/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 */
/* hu_selftest.c - App Kit self-test. Build it with `make -C opendh_kit` and run it in the
 * emulator guest (docs/first-app.md).
 * Prints "ok <name>" / "FAIL <name>" per check and "ODH_SELFTEST PASS|FAIL n/m". */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <string.h>
#include <unistd.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include "odh_app.h"
#include "odh_guard.h"
#include "odh_hardkeys.h"
#include "odh_input.h"
#include "odh_keysock.h"

static int g_n, g_ok;
static void check(const char *name, int cond)
{
    g_n++;
    if (cond) g_ok++;
    printf("%s %s\n", cond ? "ok" : "FAIL", name);
    fflush(stdout);
}

static Window mk(Display *d, const char *name, int x, int y, int w, int h, int ovr)
{
    XSetWindowAttributes a;
    Window win;
    memset(&a, 0, sizeof(a));
    a.override_redirect = ovr;
    win = XCreateWindow(d, DefaultRootWindow(d), x, y, w, h, 0, CopyFromParent, InputOutput,
                        CopyFromParent, CWOverrideRedirect, &a);
    XStoreName(d, win, name);
    XMapRaised(d, win);
    XSync(d, False);
    return win;
}

static int verdict(odh_guard *g)
{
    char why[96];
    XSync(g->dpy, False);
    return odh_guard_check(g, why, sizeof(why));
}

int main(void)
{
    Display *d = XOpenDisplay(NULL);
    odh_guard g;
    odh_app a, b;
    Window own, osd, part, cover, cam;
    int saw_root_map = 0;

    if (!d) { printf("ODH_SELFTEST FAIL no display\n"); return 1; }

    /* ---- odh_guard ---- */
    own = mk(d, "OdhSelftest", 0, 0, 1280, 720, 1);
    odh_guard_init(&g, d, own);
    check("guard: own window alone is ok", verdict(&g) == ODH_GUARD_OK);
    osd = mk(d, "osd-strip", 0, 0, 1280, 93, 1);
    check("guard: 1280x93 OSD strip above is not a takeover", verdict(&g) == ODH_GUARD_OK);
    part = mk(d, "partial", 100, 200, 640, 400, 0);
    check("guard: partial window above is not a takeover", verdict(&g) == ODH_GUARD_OK);
    cover = mk(d, "AppFactoryScreen", 0, 93, 1280, 627, 0);
    while (XPending(d)) {
        XEvent ev;
        XNextEvent(d, &ev);
        if (ev.type == MapNotify && odh_guard_event(&g, &ev)) saw_root_map = 1;
    }
    check("guard: root MapNotify reaches the app's event loop", saw_root_map);
    check("guard: window above covering (0,93)-(1280,720) is COVERED", verdict(&g) == ODH_GUARD_COVERED);
    XLowerWindow(d, cover);
    check("guard: the same window below ours is ok", verdict(&g) == ODH_GUARD_OK);
    XDestroyWindow(d, cover);
    check("guard: no camera before AppCamera maps", !odh_guard_camera_up(d));
    cam = mk(d, "AppCamera", 0, 0, 320, 240, 0);
    XLowerWindow(d, cam);
    check("guard: AppCamera anywhere, even below us, is CAMERA", verdict(&g) == ODH_GUARD_CAMERA);
    check("guard: camera_up() sees AppCamera before our window", odh_guard_camera_up(d));
    XDestroyWindow(d, cam);
    XDestroyWindow(d, part);
    XDestroyWindow(d, osd);
    check("guard: ok again after the factory windows go", verdict(&g) == ODH_GUARD_OK);
    XUnmapWindow(d, own);
    check("guard: own window unmapped by someone else is UNMAPPED", verdict(&g) == ODH_GUARD_OWN_UNMAPPED);
    check("guard: names match the lifecycle leave reasons",
          !strcmp(odh_guard_name(ODH_GUARD_CAMERA), ODH_LEAVE_CAMERA) &&
          !strcmp(odh_guard_name(ODH_GUARD_COVERED), ODH_LEAVE_COVERED) &&
          !strcmp(odh_guard_name(ODH_GUARD_OWN_UNMAPPED), ODH_LEAVE_UNMAPPED));

    /* ---- odh_app ---- */
    mkdir("/tmp/opendh", 0777);
    {
        FILE *f = fopen("/tmp/opendh/foreground", "w");
        if (f) { fputs("launcher\n", f); fclose(f); }
    }
    check("app: first copy starts", odh_app_init(&a, "selftest", ODH_APP_SINGLE, stdout) == 0);
    {
        char fg[32] = "";
        FILE *f = fopen("/tmp/opendh/foreground", "r");
        if (f) { if (!fgets(fg, sizeof(fg), f)) fg[0] = 0; fclose(f); }
        check("app: init names the app in /tmp/opendh/foreground", !strcmp(fg, "selftest\n"));
    }
    check("app: second copy is refused", odh_app_init(&b, "selftest", ODH_APP_SINGLE, stdout) == -1);
    check("app: running, no stop yet", !odh_app_should_stop(&a));
    check("app: knob is the app's (no leave)", !odh_app_key(&a, HK_KNOB, 82) && !a.reason);
    check("app: steering wheel is the app's (no leave)", !odh_app_key(&a, HK_WHEEL, 64) && !a.reason);
    check("app: a factory button leaves", odh_app_key(&a, HK_NAV, 2) && odh_app_should_stop(&a));
    odh_app_leave(&a, ODH_LEAVE_BACK, "later reasons are ignored");
    check("app: first reason wins, exit 20", !strcmp(a.reason, ODH_LEAVE_BUTTON) && a.code == ODH_EXIT_FACTORY);
    odh_app_hide(&a, NULL, NULL, d, own);
    check("app: finish returns 20", odh_app_finish(&a) == ODH_EXIT_FACTORY);
    {
        char fg[32] = "";
        FILE *f = fopen("/tmp/opendh/foreground", "r");
        if (f) { if (!fgets(fg, sizeof(fg), f)) fg[0] = 0; fclose(f); }
        check("app: finish gives the foreground back", !strcmp(fg, "launcher\n"));
        unlink("/tmp/opendh/foreground");
    }
    {
        FILE *f = fopen("/tmp/opendh/selftest.state", "r");
        char buf[256] = "";
        if (f) { size_t n = fread(buf, 1, sizeof(buf) - 1, f); buf[n] = 0; fclose(f); }
        check("app: state file says exited, reason button, code 20",
              strstr(buf, "state=exited") && strstr(buf, "reason=button") && strstr(buf, "code=20"));
    }
    check("app: lock released after finish", odh_app_init(&b, "selftest", ODH_APP_SINGLE, stdout) == 0);
    {
        FILE *f = fopen("/tmp/opendh/selftest.stop", "w");
        if (f) fclose(f);
        check("app: stop file -> leave stop, exit 0", odh_app_should_stop(&b) && b.code == ODH_EXIT_BACK &&
              !strcmp(b.reason, ODH_LEAVE_STOP));
        odh_app_finish(&b);
    }
    check("app: exit codes per reason",
          odh_exit_code_for(ODH_LEAVE_HOME) == 20 && odh_exit_code_for(ODH_LEAVE_CAMERA) == 20 &&
          odh_exit_code_for(ODH_LEAVE_COVERED) == 20 && odh_exit_code_for(ODH_LEAVE_BACK) == 0 &&
          odh_exit_code_for(ODH_LEAVE_IDLE) == 0 && odh_exit_code_for(ODH_LEAVE_DONE) == 0 &&
          odh_exit_code_for(ODH_LEAVE_ERROR) == 1);


    /* ---- key events: odh_keysock publisher + odh_input client (key-events.md 1.0) ---- */
    {
        odh_keysock ks;
        odh_input in, in2;
        odh_key k;
        int got;
        unlink("/tmp/opendh/foreground");
        odh_input_open(&in, "selftest", stdout);
        check("keys: no publisher -> socket down, nothing delivered", !odh_input_poll(&in, &k) && !in.socket_up);
        check("keys: publisher opens /tmp/opendh/keys", odh_keysock_open(&ks, ODH_KEYSOCK_PATH) == 0);
        in.next_sub = 0;
        odh_input_poll(&in, &k);
        odh_keysock_service(&ks);
        check("keys: client SUB reaches the publisher", in.socket_up && ks.n == 1);
        odh_keysock_publish(&ks, "keys", 37, 1);
        odh_keysock_publish(&ks, "keys", 37, 0);
        got = odh_input_poll(&in, &k);
        check("keys: HOME press arrives over the socket", got && k.cls == HK_HOME && k.code == 37 &&
              !strcmp(k.source, "socket"));
        check("keys: the release is not delivered as a press", !odh_input_poll(&in, &k));
        {
            FILE *f = fopen("/tmp/opendh/foreground", "w");
            if (f) { fputs("someone-else\n", f); fclose(f); }
        }
        odh_keysock_publish(&ks, "keys", 82, 1);
        odh_keysock_publish(&ks, "keys", 2, 1);
        got = odh_input_poll(&in, &k);
        check("keys: knob dropped when another app is foreground; factory button still delivered",
              got && k.cls == HK_NAV && k.code == 2 && !odh_input_poll(&in, &k));
        {
            FILE *f = fopen("/tmp/opendh/foreground", "w");
            if (f) { fputs("selftest\n", f); fclose(f); }
        }
        odh_keysock_publish(&ks, "dial", 8, -1);
        got = odh_input_poll(&in, &k);
        check("keys: dial detent delivered as knob to the foreground app", got && k.cls == HK_KNOB && k.value == -1);
        unlink("/tmp/opendh/foreground");
        odh_input_open(&in2, "selftest2", stdout);
        in2.next_sub = 0;
        odh_input_poll(&in2, &k);
        odh_keysock_service(&ks);
        check("keys: two subscribers", ks.n == 2);
        close(in2.fd);                      /* dies without UNSUB */
        unlink(in2.path);
        odh_keysock_publish(&ks, "keys", 64, 1);
        check("keys: a dead subscriber is dropped at once", ks.n == 1);
        got = odh_input_poll(&in, &k);
        check("keys: wheel key delivered with class wheel", got && k.cls == HK_WHEEL && k.code == 64);
        check("keys: no sequence gaps", in.gaps == 0);
        odh_input_close(&in);
        odh_keysock_service(&ks);
        check("keys: UNSUB on close removes the subscriber", ks.n == 0);
        {   /* evdev fallback (no socket): a dial turn keeps its sign, as the socket gives it */
            odh_input ie;
            int pfd[2];
            struct hk_input_event ev[3];
            memset(ev, 0, sizeof(ev));
            odh_input_open(&ie, "selftest3", stdout);
            ie.next_sub = 1e18;                  /* never subscribe: the socket stays down */
            if (pipe(pfd) == 0 && ie.ev.nfd < HK_MAX_FD) {
                fcntl(pfd[0], F_SETFL, O_NONBLOCK);
                ie.ev.fd[ie.ev.nfd++] = pfd[0];
                ev[0].type = 2; ev[0].code = 1; ev[0].value = -1;     /* REL_Y, counter-clockwise */
                ev[1].type = 2; ev[1].code = 1; ev[1].value = -1;
                write(pfd[1], ev, 2 * sizeof(ev[0]));
                got = odh_input_poll(&ie, &k);
                check("keys: evdev dial turn keeps its sign (ccw x2 -> -2 on REL_Y)",
                      got && k.cls == HK_KNOB && k.code == 1 && k.value == -2 && !strcmp(k.source, "evdev"));
                ev[0].type = 1; ev[0].code = 37; ev[0].value = 1;     /* HOME beats a turn */
                ev[1].type = 2; ev[1].code = 1; ev[1].value = 1;
                write(pfd[1], ev, 2 * sizeof(ev[0]));
                got = odh_input_poll(&ie, &k);
                check("keys: evdev HOME press wins over a turn in the same read",
                      got && k.cls == HK_HOME && k.code == 37 && k.value == 1);
                close(pfd[1]);
            }
            odh_input_close(&ie);
        }
        {
            unsigned long seq; char src[8]; int code, value, cls;
            check("keys: parser accepts v1.0 lines with extra fields and rejects other magics",
                  !odh_input_parse("ODHK1 5 123 keys 37 1 home extra", &seq, src, sizeof(src), &code, &value, &cls) &&
                  seq == 5 && code == 37 && cls == HK_HOME &&
                  odh_input_parse("ODHK2 5 123 keys 37 1 home", &seq, src, sizeof(src), &code, &value, &cls) != 0);
        }
        odh_keysock_close(&ks, ODH_KEYSOCK_PATH);
    }

    XCloseDisplay(d);
    printf("ODH_SELFTEST %s %d/%d\n", g_ok == g_n ? "PASS" : "FAIL", g_ok, g_n);
    return g_ok == g_n ? 0 : 1;
}
