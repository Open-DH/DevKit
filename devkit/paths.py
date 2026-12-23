# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Where this checkout keeps things: the same code runs at a repository root or one level down."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS = ROOT if os.path.isdir(os.path.join(ROOT, "opendh_kit")) else os.path.dirname(ROOT)
KIT = os.path.join(WS, "opendh_kit")
QEMU_DIR = os.path.join(ROOT, "qemu")
