# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Output helpers: JSON mode and human tables."""

import json
import sys

#: Values that must never be printed. Every token the CLI loads or mints is added.
_SECRETS = set()
SECRET_KEYS = ("token", "secret", "password", "passphrase", "sealed")
REDACTED = "<redacted>"


def register_secret(value):
    if isinstance(value, str) and len(value) >= 16:
        _SECRETS.add(value)


def redact_text(text):
    for secret in _SECRETS:
        if secret in text:
            text = text.replace(secret, REDACTED)
    return text


def redact(value, key=None):
    """Deep copy with secret-named keys and known secret values removed."""
    if key is not None and any(part in key.lower() for part in SECRET_KEYS) \
            and isinstance(value, str) and not key.endswith(("_fp", "fingerprint")):
        return REDACTED
    if isinstance(value, dict):
        return {k: redact(v, k if isinstance(k, str) else None) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def emit_json(payload):
    sys.stdout.write(json.dumps(redact(payload), indent=2, sort_keys=True) + "\n")


def write(stream, text):
    stream.write(redact_text(text))


def table(headers, rows):
    data = [list(map(str, headers))] + [[str(cell) for cell in row] for row in rows]
    widths = [max(len(row[index]) for row in data) for index in range(len(headers))]
    return "\n".join(
        "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip()
        for row in data
    )


def human_report(payload, title=None):
    """Render a flat-ish payload as aligned key/value lines, recursing one level."""
    lines = []
    if title:
        lines.append(title)
    for key in sorted(payload):
        value = payload[key]
        if isinstance(value, dict):
            lines.append("%s:" % key)
            for sub_key in sorted(value):
                lines.append("  %-20s %s" % (sub_key, _short(value[sub_key])))
        elif isinstance(value, list):
            lines.append("%s:" % key)
            for item in value:
                lines.append("  - %s" % _short(item))
        else:
            lines.append("%-22s %s" % (key, _short(value)))
    return "\n".join(lines)


def _short(value):
    if isinstance(value, (dict, list)):
        text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    else:
        text = str(value)
    if len(text) > 110:
        text = text[:107] + "..."
    return text
