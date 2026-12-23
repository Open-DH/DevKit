# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# EGL/GLES2 over the factory Mesa GLX: QEMU virtual head unit only (see egl_glx.c).
#   make            -> out/libEGL.so.1, out/libGLESv2.so.2 (i686, glibc 2.15 or older)
# Needs the DevKit compiler: genesisctl sdk setup, then eval "$(genesisctl sdk env)".
# `--gl soft` builds these by itself. Never install them on real hardware: they stand in
# for the SGX535 driver's libraries in the processes that load them.
CFLAGS  := -std=gnu99 -Wall -Wextra -Werror -O2 -march=atom -fPIC -shared

all: out/libEGL.so.1 out/libGLESv2.so.2

out/%: Makefile
	@test -n "$(OPENDH_CC)" || { echo 'OPENDH_CC is not set: run eval "$$(genesisctl sdk env)"' >&2; exit 1; }
	@mkdir -p out
	$(OPENDH_CC) $(CFLAGS) -Wl,-soname,$(@F) $(filter %.c,$^) -lGL -lX11 -o $@
	@sha256sum $@

out/libEGL.so.1: egl_glx.c
out/libGLESv2.so.2: gles2_glx.c

clean:
	rm -rf out
.PHONY: all clean
