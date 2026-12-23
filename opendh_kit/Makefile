# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# OpenDH App Kit self-test for the head unit (OFFLINE). make -C opendh_kit
# Needs the DevKit compiler: genesisctl sdk setup, then eval "$(genesisctl sdk env)".
CFLAGS  := -std=gnu99 -Wall -Wextra -Werror -O2 -march=atom -mtune=atom -I hu
KIT_C   := hu/odh_app.c hu/odh_guard.c hu/odh_input.c

all: build/hu_selftest

build/hu_selftest: tests/hu_selftest.c $(KIT_C) $(wildcard hu/*.h)
	@test -n "$(OPENDH_CC)" || { echo 'OPENDH_CC is not set: run eval "$$(genesisctl sdk env)"' >&2; exit 1; }
	@mkdir -p build
	$(OPENDH_CC) $(CFLAGS) -o $@ tests/hu_selftest.c $(KIT_C) -lX11 -lrt

clean:
	rm -rf build
.PHONY: all clean
