/* SPDX-FileCopyrightText: 2026 OpenDH Contributors */
/* SPDX-License-Identifier: Apache-2.0 */
/*
 * libGLESv2.so.2 for the QEMU virtual head unit only: GLES2 on the factory
 * Mesa 7.9.2 libGL.so.1 (desktop GL 2.1, swrast). See egl_glx.c.
 *
 * Almost every GLES2 entry point has the same name and ABI in desktop GL, so
 * this library adds nothing for them: it links libGL.so.1 and the dynamic
 * linker resolves the app's gl* calls there. It defines only what differs:
 *   - glShaderSource: GLSL ES 1.00 source made acceptable to the desktop
 *     GLSL 1.20 compiler (drop #version 100, precision statements and OES
 *     #extension lines; define lowp/mediump/highp away);
 *   - the ES-only calls glClearDepthf, glDepthRangef,
 *     glGetShaderPrecisionFormat, glReleaseShaderCompiler, glShaderBinary;
 *   - with OPENDH_EGL_SCALE=N (egl_glx.c): glViewport, glScissor and point
 *     sizes divided by N while the window is the target;
 *   - glGetString: ES version strings, the real renderer.
 * SIMULATED: GLES2 semantics on desktop GL; precision is always highp.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned int GLenum, GLuint;
typedef int GLint, GLsizei;
typedef float GLfloat, GLclampf;
typedef double GLclampd;
typedef char GLchar;
typedef unsigned char GLubyte;

#define GL_VENDOR 0x1F00
#define GL_RENDERER 0x1F01
#define GL_VERSION 0x1F02
#define GL_EXTENSIONS 0x1F03
#define GL_SHADING_LANGUAGE_VERSION 0x8B8C
#define GL_LOW_FLOAT 0x8DF0
#define GL_MEDIUM_FLOAT 0x8DF1
#define GL_HIGH_FLOAT 0x8DF2
#define GL_LOW_INT 0x8DF3
#define GL_HIGH_INT 0x8DF5

typedef void (*proc)(void);
extern proc glXGetProcAddressARB(const unsigned char *);
extern void glClearDepth(GLclampd);
extern void glDepthRange(GLclampd, GLclampd);

static void *real(const char *name)
{
    void *p = (void *)glXGetProcAddressARB((const unsigned char *)name);
    if (!p) fprintf(stderr, "[opendh-gles2] libGL has no %s\n", name);
    return p;
}

static int gl_scale(void)
{
    static int n;
    const char *e;
    if (!n) {
        e = getenv("OPENDH_EGL_SCALE");
        n = e ? atoi(e) : 1;
        n = n < 1 ? 1 : n > 4 ? 4 : n;
    }
    return n;
}

static GLuint cur_fbo;

void glBindFramebuffer(GLenum target, GLuint fbo)
{
    static void (*fn)(GLenum, GLuint);
    if (!fn) fn = (void (*)(GLenum, GLuint))real("glBindFramebuffer");
    if (!fn) return;
    cur_fbo = fbo;
    fn(target, fbo);
}

void glViewport(GLint x, GLint y, GLsizei w, GLsizei h)
{
    static void (*fn)(GLint, GLint, GLsizei, GLsizei);
    int n = cur_fbo ? 1 : gl_scale();
    if (!fn) fn = (void (*)(GLint, GLint, GLsizei, GLsizei))real("glViewport");
    if (fn) fn(x / n, y / n, w / n, h / n);
}

void glScissor(GLint x, GLint y, GLsizei w, GLsizei h)
{
    static void (*fn)(GLint, GLint, GLsizei, GLsizei);
    int n = cur_fbo ? 1 : gl_scale();
    if (!fn) fn = (void (*)(GLint, GLint, GLsizei, GLsizei))real("glScissor");
    if (fn) fn(x / n, y / n, (w + n - 1) / n, (h + n - 1) / n);
}

static const char PREAMBLE[] = "#version 120\n#define lowp\n#define mediump\n#define highp\n";

/* Blank one directive line (keeps line numbers for compile logs). */
static void blank_line(char *p)
{
    while (*p && *p != '\n') *p++ = ' ';
}

static int line_has(const char *p, const char *w)
{
    size_t n = strlen(w);
    for (; *p && *p != '\n'; p++)
        if (!strncmp(p, w, n)) return 1;
    return 0;
}

static int starts_word(const char *s, const char *p, const char *w)
{
    size_t n = strlen(w);
    if (strncmp(p, w, n)) return 0;
    if (p > s && (p[-1] == '_' || (p[-1] >= '0' && p[-1] <= '9') ||
                  ((p[-1] | 32) >= 'a' && (p[-1] | 32) <= 'z'))) return 0;
    return p[n] == ' ' || p[n] == '\t';
}

/* The ES source made desktop-acceptable; the caller frees it. */
char *odh_gles_fix_source(const char *src)
{
    size_t n = strlen(src);
    char *out = malloc(sizeof PREAMBLE + n), *s, *p;
    if (!out) return NULL;
    memcpy(out, PREAMBLE, sizeof PREAMBLE - 1);
    s = out + sizeof PREAMBLE - 1;
    memcpy(s, src, n + 1);
    for (p = s; *p; p++) {
        if (*p == '#') {
            char *q = p + 1;
            while (*q == ' ' || *q == '\t') q++;
            if (!strncmp(q, "version", 7) || (!strncmp(q, "extension", 9) && line_has(q, "GL_OES_")))
                blank_line(p);
        } else if (starts_word(s, p, "precision")) {
            while (*p && *p != ';') *p++ = ' ';
            if (*p == ';') *p = ' ';
        }
        if (!*p) break;
    }
    return out;
}

void glShaderSource(GLuint shader, GLsizei count, const GLchar *const *string, const GLint *length)
{
    static void (*fn)(GLuint, GLsizei, const GLchar *const *, const GLint *);
    size_t total = 0;
    GLsizei i;
    char *joined, *fixed;
    const GLchar *one[1];
    if (!fn) fn = (void (*)(GLuint, GLsizei, const GLchar *const *, const GLint *))real("glShaderSource");
    if (!fn) return;
    for (i = 0; i < count; i++)
        total += length && length[i] >= 0 ? (size_t)length[i] : strlen(string[i]);
    joined = malloc(total + 1);
    if (!joined) { fn(shader, count, string, length); return; }
    total = 0;
    for (i = 0; i < count; i++) {
        size_t l = length && length[i] >= 0 ? (size_t)length[i] : strlen(string[i]);
        memcpy(joined + total, string[i], l);
        total += l;
    }
    joined[total] = 0;
    fixed = odh_gles_fix_source(joined);
    free(joined);
    if (!fixed) return;
    one[0] = fixed;
    if (gl_scale() > 1 && strstr(fixed, "gl_PointSize")) {
        /* sprites are sized in pixels: shrink them with the buffer */
        char tail[160];
        const GLchar *parts[4];
        const char *body = fixed + strlen("#version 120\n");
        snprintf(tail, sizeof tail, "\n#undef main\nvoid main() { odh_main(); gl_PointSize /= %d.0; }\n", gl_scale());
        parts[0] = "#version 120\n"; parts[1] = "#define main odh_main\n"; parts[2] = body; parts[3] = tail;
        fn(shader, 4, parts, NULL);
    } else
        fn(shader, 1, one, NULL);
    if (getenv("OPENDH_EGL_TRACE")) fprintf(stderr, "[opendh-gles2] shader %u:\n%s\n", shader, fixed);
    free(fixed);
}

const GLubyte *glGetString(GLenum name)
{
    static const GLubyte *(*fn)(GLenum);
    static char ext[8192];
    if (!fn) fn = (const GLubyte *(*)(GLenum))real("glGetString");
    switch (name) {
    case GL_VERSION:
        return (const GLubyte *)"OpenGL ES 2.0 OpenDH-QEMU (Mesa 7.9.2 swrast via GLX; SIMULATED)";
    case GL_SHADING_LANGUAGE_VERSION:
        return (const GLubyte *)"OpenGL ES GLSL ES 1.00";
    case GL_EXTENSIONS:
        if (!ext[0] && fn) {
            const char *e = (const char *)fn(GL_EXTENSIONS);
            snprintf(ext, sizeof ext, "GL_OES_texture_npot GL_OES_rgb8_rgba8 GL_OES_element_index_uint "
                     "GL_OES_standard_derivatives GL_OES_depth24 %s", e ? e : "");
        }
        return (const GLubyte *)ext;
    }
    return fn ? fn(name) : NULL;
}

void glClearDepthf(GLclampf d) { glClearDepth(d); }
void glDepthRangef(GLclampf n, GLclampf f) { glDepthRange(n, f); }
void glReleaseShaderCompiler(void) {}

/* No binary formats (GL_NUM_SHADER_BINARY_FORMATS is 0), so nothing to load. */
void glShaderBinary(GLsizei n, const GLuint *shaders, GLenum fmt, const void *bin, GLsizei len)
{
    (void)n; (void)shaders; (void)fmt; (void)bin; (void)len;
}

void glGetShaderPrecisionFormat(GLenum shadertype, GLenum ptype, GLint *range, GLint *precision)
{
    (void)shadertype;
    if (ptype >= GL_LOW_INT && ptype <= GL_HIGH_INT) {
        range[0] = 31; range[1] = 30; *precision = 0;
    } else {
        range[0] = 127; range[1] = 127; *precision = 23;   /* IEEE single, every precision */
    }
}
