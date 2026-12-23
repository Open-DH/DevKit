/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 */
/*
 * libEGL.so.1 for the QEMU virtual head unit only: EGL 1.4 over GLX.
 *
 * The DIS renders GLES2 through Imagination's EGL on the SGX535 (EMGD); QEMU
 * has neither, so the factory libEGL fails to initialise. The factory image
 * also ships Mesa 7.9.2's libGL and swrast_dri.so, and its Xorg loads GLX with
 * the DRISWRAST provider. This library implements the EGL calls OpenDH apps
 * make on top of that GLX, and libGLESv2.so.2 (gles2_glx.c) forwards GLES2 to
 * the same libGL. Nothing factory is modified: apps opt in per process with
 * LD_LIBRARY_PATH (`genesisctl emulator launch --gl soft`).
 *
 * SIMULATED rendering: a desktop GL 2.1 software rasteriser, not SGX535. It
 * shows what an app draws; it says nothing about SGX performance, precision,
 * overlay planes or EMGD behaviour.
 *
 * Two optional per-process switches, for speed and measurement only:
 *   OPENDH_EGL_SCALE=2..4  draw at 1/N of the panel in each direction and
 *                          enlarge at swap (nearest neighbour). swrast is fill
 *                          bound, so this is the main speed control. The app
 *                          still sees the full window size; its own
 *                          glReadPixels and gl_FragCoord see the small buffer.
 *   OPENDH_EGL_STATS=1     one line on stderr about every 2 s with the frame rate.
 *
 * Window surfaces only (what the apps use). One config per GLX visual that
 * GLX offers for RGBA double-buffered rendering. ASCII, C99, built with the
 * DevKit SDK (Makefile).
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <sys/resource.h>
#include <sys/time.h>

typedef int32_t EGLint;
typedef uint32_t EGLBoolean, EGLenum;
typedef void *EGLDisplay, *EGLConfig, *EGLSurface, *EGLContext;
typedef void (*eglproc)(void);

#define EGL_FALSE 0
#define EGL_TRUE 1
#define EGL_DONT_CARE (-1)
#define EGL_SUCCESS 0x3000
#define EGL_NOT_INITIALIZED 0x3001
#define EGL_BAD_ALLOC 0x3003
#define EGL_BAD_ATTRIBUTE 0x3004
#define EGL_BAD_CONFIG 0x3005
#define EGL_BAD_CONTEXT 0x3006
#define EGL_BAD_DISPLAY 0x3008
#define EGL_BAD_MATCH 0x3009
#define EGL_BAD_NATIVE_WINDOW 0x300B
#define EGL_BAD_PARAMETER 0x300C
#define EGL_BAD_SURFACE 0x300D
#define EGL_BUFFER_SIZE 0x3020
#define EGL_ALPHA_SIZE 0x3021
#define EGL_BLUE_SIZE 0x3022
#define EGL_GREEN_SIZE 0x3023
#define EGL_RED_SIZE 0x3024
#define EGL_DEPTH_SIZE 0x3025
#define EGL_STENCIL_SIZE 0x3026
#define EGL_CONFIG_CAVEAT 0x3027
#define EGL_CONFIG_ID 0x3028
#define EGL_LEVEL 0x3029
#define EGL_MAX_PBUFFER_HEIGHT 0x302A
#define EGL_MAX_PBUFFER_PIXELS 0x302B
#define EGL_MAX_PBUFFER_WIDTH 0x302C
#define EGL_NATIVE_RENDERABLE 0x302D
#define EGL_NATIVE_VISUAL_ID 0x302E
#define EGL_NATIVE_VISUAL_TYPE 0x302F
#define EGL_SAMPLES 0x3031
#define EGL_SAMPLE_BUFFERS 0x3032
#define EGL_SURFACE_TYPE 0x3033
#define EGL_TRANSPARENT_TYPE 0x3034
#define EGL_NONE 0x3038
#define EGL_BIND_TO_TEXTURE_RGB 0x3039
#define EGL_BIND_TO_TEXTURE_RGBA 0x303A
#define EGL_MIN_SWAP_INTERVAL 0x303B
#define EGL_MAX_SWAP_INTERVAL 0x303C
#define EGL_LUMINANCE_SIZE 0x303D
#define EGL_ALPHA_MASK_SIZE 0x303E
#define EGL_COLOR_BUFFER_TYPE 0x303F
#define EGL_RENDERABLE_TYPE 0x3040
#define EGL_CONFORMANT 0x3042
#define EGL_SLOW_CONFIG 0x3050
#define EGL_RGB_BUFFER 0x308E
#define EGL_VENDOR 0x3053
#define EGL_VERSION 0x3054
#define EGL_EXTENSIONS 0x3055
#define EGL_HEIGHT 0x3056
#define EGL_WIDTH 0x3057
#define EGL_DRAW 0x3059
#define EGL_READ 0x305A
#define EGL_RENDER_BUFFER 0x3086
#define EGL_BACK_BUFFER 0x3084
#define EGL_CLIENT_APIS 0x308D
#define EGL_CONTEXT_CLIENT_VERSION 0x3098
#define EGL_OPENGL_ES_API 0x30A0
#define EGL_WINDOW_BIT 0x0004
#define EGL_OPENGL_ES2_BIT 0x0004

/* GLX 1.2 from the factory libGL.so.1 (Mesa 7.9.2). */
typedef struct __GLXcontextRec *GLXContext;
typedef XID GLXDrawable;
#define GLX_RGBA 4
#define GLX_DOUBLEBUFFER 5
#define GLX_RED_SIZE 8
#define GLX_GREEN_SIZE 9
#define GLX_BLUE_SIZE 10
#define GLX_ALPHA_SIZE 11
#define GLX_DEPTH_SIZE 12
#define GLX_STENCIL_SIZE 13
#define GLX_USE_GL 1
#define GLX_BUFFER_SIZE 2
extern Bool glXQueryExtension(Display *, int *, int *);
extern int glXGetConfig(Display *, XVisualInfo *, int, int *);
extern GLXContext glXCreateContext(Display *, XVisualInfo *, GLXContext, Bool);
extern void glXDestroyContext(Display *, GLXContext);
extern Bool glXMakeCurrent(Display *, GLXDrawable, GLXContext);
extern void glXSwapBuffers(Display *, GLXDrawable);
extern eglproc glXGetProcAddressARB(const unsigned char *);
extern void glFinish(void);
extern void glReadPixels(int, int, int, int, unsigned, unsigned, void *);
#define GL_BGRA 0x80E1
#define GL_UNSIGNED_BYTE 0x1401

#define MAX_CONFIGS 16

typedef struct {
    int id;                      /* EGL_CONFIG_ID, 1-based */
    XVisualInfo vi;
    int r, g, b, a, depth, stencil, buffer;
} cfg_t;

typedef struct {
    Display *x;
    int own_x, initialized, ncfg;
    cfg_t cfg[MAX_CONFIGS];
} dpy_t;

typedef struct {
    dpy_t *d; cfg_t *c;
    Window win;                  /* the app's window */
    Window draw;                 /* what GLX draws to: win, or a small unmapped one */
    int scale, w, h;             /* panel size when scaled */
    uint32_t *small, *big;
    XImage *img;
    GC gc;
} surf_t;
typedef struct { dpy_t *d; cfg_t *c; GLXContext glx; } ctx_t;

static dpy_t the_dpy;
static __thread EGLint last_error = EGL_SUCCESS;
static __thread ctx_t *cur_ctx;
static __thread surf_t *cur_draw, *cur_read;
static int (*swap_interval)(int);

/* Shared with gles2_glx.c by value, not by symbol: both read the environment. */
static int egl_scale(void)
{
    const char *e = getenv("OPENDH_EGL_SCALE");
    int n = e ? atoi(e) : 1;
    return n < 1 ? 1 : n > 4 ? 4 : n;
}

static void stats(void)
{
    static int on = -1, frames;
    static double t0, c0;
    struct timeval tv;
    struct rusage ru;
    double t, c;
    if (on < 0) on = getenv("OPENDH_EGL_STATS") != NULL;
    if (!on) return;
    gettimeofday(&tv, NULL);
    getrusage(RUSAGE_SELF, &ru);
    t = tv.tv_sec + tv.tv_usec / 1e6;
    c = ru.ru_utime.tv_sec + ru.ru_stime.tv_sec + (ru.ru_utime.tv_usec + ru.ru_stime.tv_usec) / 1e6;
    if (!t0) { t0 = t; c0 = c; return; }
    frames++;
    if (t - t0 < 2.0) return;
    fprintf(stderr, "[opendh-egl] stats fps=%.2f cpu=%.0f%% rss=%ldK\n",
            frames / (t - t0), 100 * (c - c0) / (t - t0), ru.ru_maxrss);
    frames = 0; t0 = t; c0 = c;
}

/* A small unmapped window for GLX and the buffers to enlarge from. */
static int scale_setup(surf_t *s, XWindowAttributes *wa)
{
    XSetWindowAttributes at;
    int n = egl_scale();
    s->draw = s->win;
    s->scale = 1;
    if (n < 2 || wa->depth != 24 || wa->width % n || wa->height % n) return 1;
    memset(&at, 0, sizeof at);
    at.colormap = wa->colormap;
    at.override_redirect = True;
    s->w = wa->width; s->h = wa->height;
    s->small = malloc((size_t)(s->w / n) * (s->h / n) * 4);
    s->big = malloc((size_t)s->w * s->h * 4);
    if (!s->small || !s->big) return 0;
    s->draw = XCreateWindow(s->d->x, RootWindowOfScreen(wa->screen), 0, 0, s->w / n, s->h / n, 0, wa->depth,
                            InputOutput, wa->visual, CWColormap | CWOverrideRedirect, &at);
    s->img = XCreateImage(s->d->x, wa->visual, wa->depth, ZPixmap, 0, (char *)s->big, s->w, s->h, 32, 0);
    s->gc = XCreateGC(s->d->x, s->win, 0, NULL);
    if (!s->draw || !s->img || !s->gc) return 0;
    XSync(s->d->x, False);
    s->scale = n;
    fprintf(stderr, "[opendh-egl] drawing at %dx%d, enlarged %dx\n", s->w / n, s->h / n, n);
    return 1;
}

static void scale_present(surf_t *s)
{
    int n = s->scale, w = s->w / n, h = s->h / n, x, y, i;
    glReadPixels(0, 0, w, h, GL_BGRA, GL_UNSIGNED_BYTE, s->small);
    for (y = 0; y < h; y++) {
        const uint32_t *in = s->small + (size_t)(h - 1 - y) * w;
        uint32_t *row = s->big + (size_t)y * n * s->w, *out = row;
        for (x = 0; x < w; x++)
            for (i = 0; i < n; i++) *out++ = in[x];
        for (i = 1; i < n; i++) memcpy(row + (size_t)i * s->w, row, (size_t)s->w * 4);
    }
    XPutImage(s->d->x, s->win, s->gc, s->img, 0, 0, 0, 0, s->w, s->h);
    XSync(s->d->x, False);
}

static EGLBoolean fail(EGLint err) { last_error = err; return EGL_FALSE; }
static EGLBoolean ok(void) { last_error = EGL_SUCCESS; return EGL_TRUE; }

static void trace(const char *what)
{
    static int on = -1;
    if (on < 0) on = getenv("OPENDH_EGL_TRACE") != NULL;
    if (on) fprintf(stderr, "[opendh-egl] %s\n", what);
}

static dpy_t *check_dpy(EGLDisplay dpy, int need_init)
{
    if (dpy != (EGLDisplay)&the_dpy) { last_error = EGL_BAD_DISPLAY; return NULL; }
    if (need_init && !the_dpy.initialized) { last_error = EGL_NOT_INITIALIZED; return NULL; }
    return &the_dpy;
}

static cfg_t *check_cfg(dpy_t *d, EGLConfig c)
{
    int i;
    for (i = 0; i < d->ncfg; i++)
        if ((EGLConfig)&d->cfg[i] == c) return &d->cfg[i];
    last_error = EGL_BAD_CONFIG;
    return NULL;
}

EGLint eglGetError(void)
{
    EGLint e = last_error;
    last_error = EGL_SUCCESS;
    return e;
}

EGLDisplay eglGetDisplay(void *native)
{
    trace("eglGetDisplay");
    if (!the_dpy.x) {
        the_dpy.x = native ? (Display *)native : XOpenDisplay(NULL);
        the_dpy.own_x = native == NULL;
        if (!the_dpy.x) return (EGLDisplay)0;
    }
    return (EGLDisplay)&the_dpy;
}

static void load_configs(dpy_t *d)
{
    XVisualInfo tmpl, *vis;
    int n = 0, i;
    memset(&tmpl, 0, sizeof tmpl);
    tmpl.screen = DefaultScreen(d->x);
    vis = XGetVisualInfo(d->x, VisualScreenMask, &tmpl, &n);
    d->ncfg = 0;
    /* The default visual first: apps create their window with it. */
    for (i = 0; i < 2; i++) {
        int k;
        for (k = 0; k < n && d->ncfg < MAX_CONFIGS; k++) {
            XVisualInfo *v = &vis[k];
            int is_default = v->visualid == XVisualIDFromVisual(DefaultVisual(d->x, tmpl.screen));
            int gl = 0, rgba = 0, dbl = 0;
            cfg_t *c;
            if ((i == 0) != is_default) continue;
            if (v->class != TrueColor) continue;
            if (glXGetConfig(d->x, v, GLX_USE_GL, &gl) || !gl) continue;
            glXGetConfig(d->x, v, GLX_RGBA, &rgba);
            glXGetConfig(d->x, v, GLX_DOUBLEBUFFER, &dbl);
            if (!rgba || !dbl) continue;
            c = &d->cfg[d->ncfg];
            memset(c, 0, sizeof *c);
            c->id = d->ncfg + 1;
            c->vi = *v;
            glXGetConfig(d->x, v, GLX_RED_SIZE, &c->r);
            glXGetConfig(d->x, v, GLX_GREEN_SIZE, &c->g);
            glXGetConfig(d->x, v, GLX_BLUE_SIZE, &c->b);
            glXGetConfig(d->x, v, GLX_ALPHA_SIZE, &c->a);
            glXGetConfig(d->x, v, GLX_DEPTH_SIZE, &c->depth);
            glXGetConfig(d->x, v, GLX_STENCIL_SIZE, &c->stencil);
            glXGetConfig(d->x, v, GLX_BUFFER_SIZE, &c->buffer);
            d->ncfg++;
        }
    }
    if (vis) XFree(vis);
}

EGLBoolean eglInitialize(EGLDisplay dpy, EGLint *major, EGLint *minor)
{
    dpy_t *d = check_dpy(dpy, 0);
    int eb, ev;
    trace("eglInitialize");
    if (!d) return EGL_FALSE;
    if (!d->initialized) {
        if (!glXQueryExtension(d->x, &eb, &ev)) return fail(EGL_NOT_INITIALIZED);
        load_configs(d);
        if (!d->ncfg) return fail(EGL_NOT_INITIALIZED);
        swap_interval = (int (*)(int))glXGetProcAddressARB((const unsigned char *)"glXSwapIntervalSGI");
        d->initialized = 1;
        fprintf(stderr, "[opendh-egl] EGL 1.4 over GLX (Mesa swrast, QEMU only): %d config(s)\n", d->ncfg);
    }
    if (major) *major = 1;
    if (minor) *minor = 4;
    return ok();
}

EGLBoolean eglTerminate(EGLDisplay dpy)
{
    dpy_t *d = check_dpy(dpy, 0);
    if (!d) return EGL_FALSE;
    d->initialized = 0;
    return ok();
}

const char *eglQueryString(EGLDisplay dpy, EGLint name)
{
    if (!check_dpy(dpy, 1)) return NULL;
    last_error = EGL_SUCCESS;
    switch (name) {
    case EGL_VENDOR: return "OpenDH QEMU (EGL over GLX, Mesa swrast; SIMULATED)";
    case EGL_VERSION: return "1.4 OpenDH-QEMU";
    case EGL_EXTENSIONS: return "";
    case EGL_CLIENT_APIS: return "OpenGL_ES";
    }
    last_error = EGL_BAD_PARAMETER;
    return NULL;
}

static int cfg_attr(cfg_t *c, EGLint attr, EGLint *v)
{
    switch (attr) {
    case EGL_BUFFER_SIZE: *v = c->buffer; break;
    case EGL_RED_SIZE: *v = c->r; break;
    case EGL_GREEN_SIZE: *v = c->g; break;
    case EGL_BLUE_SIZE: *v = c->b; break;
    case EGL_ALPHA_SIZE: *v = c->a; break;
    case EGL_DEPTH_SIZE: *v = c->depth; break;
    case EGL_STENCIL_SIZE: *v = c->stencil; break;
    case EGL_CONFIG_ID: *v = c->id; break;
    case EGL_NATIVE_VISUAL_ID: *v = (EGLint)c->vi.visualid; break;
    case EGL_NATIVE_VISUAL_TYPE: *v = TrueColor; break;
    case EGL_NATIVE_RENDERABLE: *v = EGL_TRUE; break;
    case EGL_SURFACE_TYPE: *v = EGL_WINDOW_BIT; break;
    case EGL_RENDERABLE_TYPE: case EGL_CONFORMANT: *v = EGL_OPENGL_ES2_BIT; break;
    case EGL_COLOR_BUFFER_TYPE: *v = EGL_RGB_BUFFER; break;
    case EGL_CONFIG_CAVEAT: *v = EGL_SLOW_CONFIG; break;   /* honest: software */
    case EGL_MIN_SWAP_INTERVAL: *v = 0; break;
    case EGL_MAX_SWAP_INTERVAL: *v = 1; break;
    case EGL_SAMPLES: case EGL_SAMPLE_BUFFERS: case EGL_LEVEL: case EGL_LUMINANCE_SIZE:
    case EGL_ALPHA_MASK_SIZE: case EGL_MAX_PBUFFER_WIDTH: case EGL_MAX_PBUFFER_HEIGHT:
    case EGL_MAX_PBUFFER_PIXELS: case EGL_BIND_TO_TEXTURE_RGB: case EGL_BIND_TO_TEXTURE_RGBA:
        *v = 0; break;
    case EGL_TRANSPARENT_TYPE: *v = EGL_NONE; break;
    default: return 0;
    }
    return 1;
}

/* Does config c satisfy one requested attribute? (EGL 1.4 table 3.4 rules.) */
static int cfg_match(cfg_t *c, EGLint attr, EGLint want)
{
    EGLint have;
    if (want == EGL_DONT_CARE) return 1;
    if (!cfg_attr(c, attr, &have)) return -1;
    switch (attr) {
    case EGL_SURFACE_TYPE: case EGL_RENDERABLE_TYPE: case EGL_CONFORMANT:
        return (have & want) == want;
    case EGL_CONFIG_ID: case EGL_NATIVE_VISUAL_TYPE: case EGL_COLOR_BUFFER_TYPE:
    case EGL_CONFIG_CAVEAT: case EGL_LEVEL: case EGL_TRANSPARENT_TYPE:
        return attr == EGL_CONFIG_CAVEAT ? 1 : have == want;
    case EGL_NATIVE_RENDERABLE:
        return 1;
    default:
        return have >= want;   /* sizes and counts: at least */
    }
}

EGLBoolean eglGetConfigs(EGLDisplay dpy, EGLConfig *configs, EGLint size, EGLint *num)
{
    dpy_t *d = check_dpy(dpy, 1);
    int i, n = 0;
    if (!d) return EGL_FALSE;
    if (!num) return fail(EGL_BAD_PARAMETER);
    for (i = 0; i < d->ncfg; i++) {
        if (configs && n < size) configs[n] = (EGLConfig)&d->cfg[i];
        if (!configs || n < size) n++;
    }
    *num = configs ? n : d->ncfg;
    return ok();
}

EGLBoolean eglChooseConfig(EGLDisplay dpy, const EGLint *attrs, EGLConfig *configs,
                           EGLint size, EGLint *num)
{
    dpy_t *d = check_dpy(dpy, 1);
    int i, n = 0;
    trace("eglChooseConfig");
    if (!d) return EGL_FALSE;
    if (!num) return fail(EGL_BAD_PARAMETER);
    for (i = 0; i < d->ncfg; i++) {
        const EGLint *a;
        int m = 1;
        for (a = attrs; a && a[0] != EGL_NONE && m; a += 2) {
            int r = cfg_match(&d->cfg[i], a[0], a[1]);
            if (r < 0) return fail(EGL_BAD_ATTRIBUTE);
            m = r;
        }
        if (!m) continue;
        if (configs && n < size) configs[n] = (EGLConfig)&d->cfg[i];
        n++;
    }
    *num = configs && n > size ? size : n;
    return ok();
}

EGLBoolean eglGetConfigAttrib(EGLDisplay dpy, EGLConfig config, EGLint attr, EGLint *value)
{
    dpy_t *d = check_dpy(dpy, 1);
    cfg_t *c = d ? check_cfg(d, config) : NULL;
    if (!c) return EGL_FALSE;
    if (!value || !cfg_attr(c, attr, value)) return fail(EGL_BAD_ATTRIBUTE);
    return ok();
}

EGLSurface eglCreateWindowSurface(EGLDisplay dpy, EGLConfig config, void *native, const EGLint *attrs)
{
    dpy_t *d = check_dpy(dpy, 1);
    cfg_t *c = d ? check_cfg(d, config) : NULL;
    XWindowAttributes wa;
    surf_t *s;
    (void)attrs;
    trace("eglCreateWindowSurface");
    if (!c) return (EGLSurface)0;
    if (!native || !XGetWindowAttributes(d->x, (Window)(uintptr_t)native, &wa)) {
        last_error = EGL_BAD_NATIVE_WINDOW;
        return (EGLSurface)0;
    }
    if (XVisualIDFromVisual(wa.visual) != c->vi.visualid && wa.depth != c->vi.depth) {
        last_error = EGL_BAD_MATCH;
        return (EGLSurface)0;
    }
    s = calloc(1, sizeof *s);
    if (!s) { last_error = EGL_BAD_ALLOC; return (EGLSurface)0; }
    s->d = d; s->c = c; s->win = (Window)(uintptr_t)native;
    if (!scale_setup(s, &wa)) { free(s); last_error = EGL_BAD_ALLOC; return (EGLSurface)0; }
    last_error = EGL_SUCCESS;
    return (EGLSurface)s;
}

EGLSurface eglCreatePbufferSurface(EGLDisplay dpy, EGLConfig config, const EGLint *attrs)
{
    (void)dpy; (void)config; (void)attrs;
    last_error = EGL_BAD_MATCH;   /* window surfaces only */
    return (EGLSurface)0;
}

EGLSurface eglCreatePixmapSurface(EGLDisplay dpy, EGLConfig config, unsigned long pixmap, const EGLint *attrs)
{
    (void)dpy; (void)config; (void)pixmap; (void)attrs;
    last_error = EGL_BAD_MATCH;
    return (EGLSurface)0;
}

EGLBoolean eglDestroySurface(EGLDisplay dpy, EGLSurface surface)
{
    if (!check_dpy(dpy, 1)) return EGL_FALSE;
    if (!surface) return fail(EGL_BAD_SURFACE);
    if (cur_draw == surface || cur_read == surface) {   /* deferred, as EGL allows */
        return ok();
    }
    if (((surf_t *)surface)->scale > 1) {
        surf_t *s = surface;
        XDestroyWindow(s->d->x, s->draw);
        XDestroyImage(s->img);   /* frees big */
        XFreeGC(s->d->x, s->gc);
        free(s->small);
    }
    free(surface);
    return ok();
}

EGLBoolean eglQuerySurface(EGLDisplay dpy, EGLSurface surface, EGLint attr, EGLint *value)
{
    dpy_t *d = check_dpy(dpy, 1);
    surf_t *s = surface;
    Window root;
    int x, y;
    unsigned w, h, bw, depth;
    if (!d) return EGL_FALSE;
    if (!s || !value) return fail(EGL_BAD_SURFACE);
    switch (attr) {
    case EGL_WIDTH: case EGL_HEIGHT:
        if (!XGetGeometry(d->x, s->win, &root, &x, &y, &w, &h, &bw, &depth)) return fail(EGL_BAD_SURFACE);
        *value = attr == EGL_WIDTH ? (EGLint)w : (EGLint)h;
        return ok();
    case EGL_CONFIG_ID: *value = s->c->id; return ok();
    case EGL_RENDER_BUFFER: *value = EGL_BACK_BUFFER; return ok();
    }
    return fail(EGL_BAD_ATTRIBUTE);
}

EGLBoolean eglSurfaceAttrib(EGLDisplay dpy, EGLSurface surface, EGLint attr, EGLint value)
{
    (void)surface; (void)attr; (void)value;
    return check_dpy(dpy, 1) ? ok() : EGL_FALSE;
}

EGLBoolean eglBindAPI(EGLenum api)
{
    return api == EGL_OPENGL_ES_API ? ok() : fail(EGL_BAD_PARAMETER);
}

EGLenum eglQueryAPI(void) { return EGL_OPENGL_ES_API; }

EGLContext eglCreateContext(EGLDisplay dpy, EGLConfig config, EGLContext share, const EGLint *attrs)
{
    dpy_t *d = check_dpy(dpy, 1);
    cfg_t *c = d ? check_cfg(d, config) : NULL;
    const EGLint *a;
    ctx_t *x;
    trace("eglCreateContext");
    if (!c) return (EGLContext)0;
    for (a = attrs; a && a[0] != EGL_NONE; a += 2) {
        if (a[0] != EGL_CONTEXT_CLIENT_VERSION) { last_error = EGL_BAD_ATTRIBUTE; return (EGLContext)0; }
        if (a[1] != 2) { last_error = EGL_BAD_CONFIG; return (EGLContext)0; }   /* GLES2 only */
    }
    x = calloc(1, sizeof *x);
    if (!x) { last_error = EGL_BAD_ALLOC; return (EGLContext)0; }
    x->d = d; x->c = c;
    x->glx = glXCreateContext(d->x, &c->vi, share ? ((ctx_t *)share)->glx : NULL, True);
    if (!x->glx) { free(x); last_error = EGL_BAD_ALLOC; return (EGLContext)0; }
    last_error = EGL_SUCCESS;
    return (EGLContext)x;
}

EGLBoolean eglDestroyContext(EGLDisplay dpy, EGLContext ctx)
{
    dpy_t *d = check_dpy(dpy, 1);
    ctx_t *x = ctx;
    if (!d) return EGL_FALSE;
    if (!x) return fail(EGL_BAD_CONTEXT);
    if (x == cur_ctx) { glXMakeCurrent(d->x, None, NULL); cur_ctx = NULL; }
    glXDestroyContext(d->x, x->glx);
    free(x);
    return ok();
}

EGLBoolean eglMakeCurrent(EGLDisplay dpy, EGLSurface draw, EGLSurface read, EGLContext ctx)
{
    dpy_t *d = check_dpy(dpy, 1);
    ctx_t *x = ctx;
    surf_t *s = draw;
    trace("eglMakeCurrent");
    if (!d) return EGL_FALSE;
    if (!x) {
        glXMakeCurrent(d->x, None, NULL);
        cur_ctx = NULL; cur_draw = cur_read = NULL;
        return ok();
    }
    if (!s || read != draw) return fail(EGL_BAD_MATCH);   /* one window surface */
    if (!glXMakeCurrent(d->x, s->draw, x->glx)) return fail(EGL_BAD_MATCH);
    cur_ctx = x; cur_draw = s; cur_read = read;
    return ok();
}

EGLContext eglGetCurrentContext(void) { return (EGLContext)cur_ctx; }

EGLSurface eglGetCurrentSurface(EGLint which)
{
    return (EGLSurface)(which == EGL_READ ? cur_read : cur_draw);
}

EGLDisplay eglGetCurrentDisplay(void) { return cur_ctx ? (EGLDisplay)&the_dpy : (EGLDisplay)0; }

EGLBoolean eglSwapBuffers(EGLDisplay dpy, EGLSurface surface)
{
    dpy_t *d = check_dpy(dpy, 1);
    surf_t *s = surface;
    if (!d) return EGL_FALSE;
    if (!s) return fail(EGL_BAD_SURFACE);
    if (s->scale > 1) scale_present(s);
    else glXSwapBuffers(d->x, s->win);
    stats();
    return ok();
}

EGLBoolean eglSwapInterval(EGLDisplay dpy, EGLint interval)
{
    if (!check_dpy(dpy, 1)) return EGL_FALSE;
    if (swap_interval && interval > 0) swap_interval(interval);
    return ok();
}

EGLBoolean eglWaitClient(void) { glFinish(); return ok(); }
EGLBoolean eglWaitGL(void) { glFinish(); return ok(); }
EGLBoolean eglWaitNative(EGLint engine) { (void)engine; XSync(the_dpy.x, False); return ok(); }
EGLBoolean eglReleaseThread(void) { return ok(); }

eglproc eglGetProcAddress(const char *name)
{
    return name ? glXGetProcAddressARB((const unsigned char *)name) : NULL;
}
