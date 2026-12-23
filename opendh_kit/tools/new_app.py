#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Generate a new OpenDH app from opendh_kit/templates/x11-app.

    new_app.py ID [--name NAME] [--dir DIR]       (genesisctl app new wraps this)

Writes DIR (default opendh_apps/ID): src/main.c, Makefile, app.manifest (v2, Home off),
conformance.ini, README.md. Refuses an existing non-empty DIR. The result builds with
the DevKit SDK and passes `genesisctl emulator test --app DIR/conformance.ini` unchanged.
"""
import argparse
import os
import re
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
WS = KIT.parent
TEMPLATE = KIT / "templates/x11-app"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
FILES = {"main.c": "src/main.c", "Makefile": "Makefile", "app.manifest": "app.manifest",
         "conformance.ini": "conformance.ini", "README.md": "README.md"}


def kit_version():
    m = re.search(r'ODH_KIT_VERSION "([^"]+)"', (KIT / "hu/odh_contract.h").read_text())
    return m.group(1)


def generate(app_id, name=None, dest=None):
    if not ID_RE.match(app_id):
        raise SystemExit("id must match %s (lowercase, digits, '-')" % ID_RE.pattern)
    name = name or app_id.replace("-", " ").title()
    if any(c in name for c in "\n\"\\@"):
        raise SystemExit("name may not contain newlines, quotes, backslashes or @")
    dest = Path(dest or WS / "opendh_apps" / app_id).resolve()
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit("%s exists and is not empty" % dest)
    kv = kit_version()
    subs = {
        "@ID@": app_id, "@NAME@": name, "@WINDOW@": "OpenDH " + name, "@KIT@": kv,
        "@KITMM@": ".".join(kv.split(".")[:2]),
        "@KITREL@": os.path.relpath(KIT, dest),
    }
    for src, rel in FILES.items():
        text = (TEMPLATE / src).read_text()
        for k, v in subs.items():
            text = text.replace(k, v)
        if re.search(r"@[A-Z]+@", text):
            raise SystemExit("unreplaced placeholder in %s" % src)
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
    return dest


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("id")
    ap.add_argument("--name")
    ap.add_argument("--dir")
    a = ap.parse_args()
    d = generate(a.id, a.name, a.dir)
    print(d)
    print("next: genesisctl emulator run %s/conformance.ini" % d)


if __name__ == "__main__":
    sys.exit(main())
