#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""Run commands in, and copy files to, the QEMU guest over its serial root shell.

The guest has no network device. The serial-shell compat patch puts a root
/bin/sh on ttyS0, which QEMU exposes as STATE/serial.sock. This module is the
only programmatic path into the guest:

    python3 guestshell.py exec 'uname -a'
    python3 guestshell.py put LOCAL /guest/path [--mode 0755]
    python3 guestshell.py push LOCAL=/guest/path [LOCAL=/guest/path ...]
    python3 guestshell.py get /guest/path LOCAL
    python3 guestshell.py interactive          # Ctrl-] leaves

exec wraps the command between start/end markers. The typed form of a marker
is quoted (__S_""TOKEN) so the tty's echo of the command line never matches
the printed marker (__S_TOKEN). put and push write a checksummed tar to
the read-only transfer disk (STATE/xfer.raw); the guest's opendh-qemu-recv
verifies it, writes DEST.opendh-new and only then renames over DEST, so a
broken transfer never replaces a working file. (Streaming files over the
serial line itself loses bytes: the console has no flow control.)

A host lock (STATE/serial.lock) serialises users of the one console.
"""
import argparse
import base64
import fcntl
import hashlib
import io
import json
import os
import select
import socket
import sys
import tarfile
import time
import uuid

class GuestShellError(Exception):
    pass


class GuestShell(object):
    def __init__(self, sock_path, lock_path=None, timeout=10.0):
        self.sock_path = sock_path
        self.lock_path = lock_path or os.path.join(os.path.dirname(sock_path), "serial.lock")
        self.timeout = timeout
        self.sock = None
        self.lock = None

    def __enter__(self):
        if not os.path.exists(self.sock_path):
            raise GuestShellError("no serial socket %s: is the guest running?" % self.sock_path)
        self.lock = open(self.lock_path, "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise GuestShellError("the serial shell is in use by another command "
                                  "(%s)" % self.lock_path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.sock_path)
        self.sock.setblocking(False)
        self._drain(0.3)
        return self

    def __exit__(self, *exc):
        if self.sock:
            self.sock.close()
        if self.lock:
            fcntl.flock(self.lock, fcntl.LOCK_UN)
            self.lock.close()

    def _send(self, data):
        if isinstance(data, str):
            data = data.encode()
        view = memoryview(data)
        while view:
            select.select([], [self.sock], [], 5)
            try:
                n = self.sock.send(view)
            except BlockingIOError:
                continue
            view = view[n:]

    def _drain(self, quiet):
        """Read until the line has been quiet for `quiet` seconds."""
        out = b""
        while True:
            r, _, _ = select.select([self.sock], [], [], quiet)
            if not r:
                return out
            chunk = self.sock.recv(65536)
            if not chunk:
                raise GuestShellError("serial socket closed")
            out += chunk

    def _until(self, marker, timeout):
        buf = b""
        end = time.time() + timeout
        while marker not in buf:
            left = end - time.time()
            if left <= 0:
                raise GuestShellError("timed out after %.0f s waiting for the guest" % timeout)
            r, _, _ = select.select([self.sock], [], [], left)
            if r:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise GuestShellError("serial socket closed")
                buf += chunk
        return buf

    def run(self, command, timeout=None):
        """Run a shell command; return (exit_code, output) with \\r removed."""
        timeout = self.timeout if timeout is None else timeout
        tok = uuid.uuid4().hex[:12]
        start, end = "__S_%s" % tok, "__E_%s" % tok
        # Leave any half-typed line, turn echo off, then mark the output.
        self._send("\x15\n")
        self._drain(0.2)
        line = 'stty -echo 2>/dev/null; echo __S_""%s; %s%s echo __E_""%s $?; stty echo 2>/dev/null\n' \
            % (tok, command, "" if command.rstrip().endswith("&") else ";", tok)
        self._send(line)
        try:
            buf = self._until(end.encode(), timeout)
        except GuestShellError:
            # The guest shell is still running the command: interrupt it, or every
            # later command queues behind it (an aplay blocked on a device without
            # DMA would wedge the serial shell).
            self._send("\x03")
            self._drain(0.5)
            self._send("stty echo 2>/dev/null\n")
            self._drain(0.3)
            raise
        if b"\n" not in buf.split(end.encode(), 1)[1]:  # exit code not complete yet
            buf += self._until(b"\n", 5)
        text = buf.decode("utf-8", "replace").replace("\r", "")
        try:
            body = text.split(start + "\n", 1)[1]
        except IndexError:
            body = text
        body, _, tail = body.partition(end)
        rc = int(tail.split()[0]) if tail.split() else -1
        self._drain(0.1)
        return rc, body

    def check(self, command, timeout=None):
        rc, out = self.run(command, timeout)
        if rc != 0:
            raise GuestShellError("guest command failed (exit %d): %s\n%s" % (rc, command, out))
        return out

    def push(self, files, timeout=300):
        """Install files in the guest: [(local_path, guest_path, mode or None)].

        The tar goes to the transfer disk (STATE/xfer.raw), and the guest's
        opendh-qemu-recv checks it and renames each file into place.
        """
        sdir = os.path.dirname(self.sock_path)
        xfer = os.path.join(sdir, "xfer.raw")
        if not os.path.exists(xfer):
            raise GuestShellError("no transfer disk %s: restart the guest with this run.py" % xfer)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for local, remote, mode in files:
                if not remote.startswith("/"):
                    raise GuestShellError("guest path must be absolute: %s" % remote)
                info = tar.gettarinfo(local, arcname=remote.lstrip("/"))
                if not info.isfile():
                    raise GuestShellError("only regular files can be pushed: %s" % local)
                if mode is not None:
                    info.mode = mode
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                with open(local, "rb") as f:
                    tar.addfile(info, f)
        data = buf.getvalue()
        limit = os.path.getsize(xfer) - 512
        if len(data) > limit:
            raise GuestShellError("push of %d bytes exceeds the %d-byte transfer disk" % (len(data), limit))
        seqf = os.path.join(sdir, "xfer.seq")
        seq = (int(open(seqf).read()) + 1) if os.path.exists(seqf) else 1
        head = ("OPENDHX1 %d %d %s\n" % (seq, len(data), hashlib.sha256(data).hexdigest())).encode()
        fd = os.open(xfer, os.O_WRONLY)
        try:
            os.pwrite(fd, data, 512)
            os.pwrite(fd, head.ljust(512, b"\0"), 0)
            os.fsync(fd)
        finally:
            os.close(fd)
        open(seqf, "w").write(str(seq))
        t0 = time.time()
        rc, out = self.run("python /usr/sbin/opendh-qemu-recv --expect-seq %d" % seq, timeout=timeout)
        recs = []
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("{"):
                recs.append(json.loads(line))
        if rc != 0 or not recs or not recs[-1].get("done"):
            raise GuestShellError("guest install failed (exit %d): %s" % (rc, out.strip()[-600:]))
        want = {r: hashlib.sha256(open(l, "rb").read()).hexdigest() for l, r, _ in files}
        for r in recs[:-1]:
            if want.get(r["file"]) != r["sha256"]:
                raise GuestShellError("guest wrote %s with sha256 %s, expected %s"
                                      % (r["file"], r["sha256"], want.get(r["file"])))
        summary = dict(recs[-1], seconds=round(time.time() - t0, 2), bytes=len(data))
        return {"files": recs[:-1], "summary": summary}

    def put(self, local, remote, mode=None, timeout=300):
        return self.push([(local, remote, mode)], timeout=timeout)

    def get(self, remote, local, timeout=600):
        rc, out = self.run("python -c %s %s" % (q_get(), shell_quote(remote)), timeout=timeout)
        if rc != 0:
            raise GuestShellError("read failed (exit %d): %s" % (rc, out.strip()[-400:]))
        lines = out.split("\n")
        digest = lines[0].strip()
        data = base64.b64decode("".join(l.strip() for l in lines[1:]))
        if hashlib.sha256(data).hexdigest() != digest:
            raise GuestShellError("checksum mismatch reading %s" % remote)
        open(local, "wb").write(data)
        return {"path": remote, "bytes": len(data), "sha256": digest}

    def interactive(self):
        """Raw passthrough between the terminal and the console; Ctrl-] leaves."""
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        sys.stderr.write("[guest serial shell: Ctrl-] to leave]\r\n")
        self._send("\n")
        try:
            tty.setraw(fd)
            while True:
                r, _, _ = select.select([fd, self.sock], [], [])
                if fd in r:
                    data = os.read(fd, 1024)
                    if b"\x1d" in data:
                        break
                    self._send(data)
                if self.sock in r:
                    chunk = self.sock.recv(65536)
                    if not chunk:
                        break
                    os.write(sys.stdout.fileno(), chunk)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stderr.write("\n")


def q_get():
    return shell_quote("import sys,base64,hashlib;d=open(sys.argv[1],'rb').read();"
                       "print hashlib.sha256(d).hexdigest();print base64.encodestring(d)")


def shell_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import prepare
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--profile", default="usa-sop-10.031")
    ap.add_argument("--state-dir")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("exec")
    e.add_argument("command")
    e.add_argument("--timeout", type=float, default=30)
    p = sub.add_parser("put")
    p.add_argument("local")
    p.add_argument("remote")
    p.add_argument("--mode", type=lambda s: int(s, 8))
    g = sub.add_parser("get")
    g.add_argument("remote")
    g.add_argument("local")
    pu = sub.add_parser("push")
    pu.add_argument("pairs", nargs="+", metavar="LOCAL=GUEST")
    sub.add_parser("interactive")
    a = ap.parse_args(argv)
    sdir = prepare.state_dir(prepare.load_profile(a.profile), a.state_dir)
    try:
        with GuestShell(os.path.join(sdir, "serial.sock")) as sh:
            if a.cmd == "exec":
                rc, out = sh.run(a.command, timeout=a.timeout)
                sys.stdout.write(out)
                return rc
            if a.cmd == "put":
                print(json.dumps(sh.put(a.local, a.remote, a.mode), indent=1))
            elif a.cmd == "push":
                pairs = [p.split("=", 1) for p in a.pairs]
                print(json.dumps(sh.push([(l, r, None) for l, r in pairs]), indent=1))
            elif a.cmd == "get":
                print(sh.get(a.remote, a.local))
            else:
                sh.interactive()
        return 0
    except GuestShellError as err:
        print("error: %s" % err, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
