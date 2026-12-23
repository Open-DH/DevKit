# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""One error type with a stable code, and the process exit codes of genesisctl."""

EXIT_OK = 0
EXIT_GENERIC = 1
EXIT_USAGE = 2
EXIT_CONFIG = 3
EXIT_OFFLINE = 7      # the emulator is not running

ERROR_EXIT = {"usage": EXIT_USAGE}


class DevkitError(Exception):
    """One failure with a stable code, a hint that says what to do, and an exit code."""

    def __init__(self, code, message, hint=None, exit_code=None, details=None):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = dict(details or {})
        self.exit_code = ERROR_EXIT.get(code, EXIT_GENERIC) if exit_code is None else exit_code

    def to_dict(self):
        payload = {"code": self.code, "message": self.message}
        if self.hint:
            payload["hint"] = self.hint
        for key, value in self.details.items():
            payload.setdefault(key, value)
        return payload

    def __str__(self):
        return "[%s] %s%s" % (self.code, self.message, " (hint: %s)" % self.hint if self.hint else "")
