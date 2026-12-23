# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""The SIMULATED phone-projection adapter on the guest's free USB 2.0 port.

stubs/cpc200_sim.py, a scripted CPC200-CCPA adapter and phone, behind QEMU's usb-redir
device. It is plugged in and out of the running guest over QMP.
"""
import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run  # noqa: E402

ADAPTER_SIM = os.path.join(HERE, "stubs", "cpc200_sim.py")
HINT = "install QEMU's usb-redir device (Debian, Ubuntu: qemu-system-x86; Fedora: qemu-device-usb-redirect)"


def adapter_paths(sdir):
    return {k: os.path.join(sdir, "cpc200." + k) for k in ("sock", "ctl", "jsonl", "stderr")}


def check_free(sdir):
    if run.attached(sdir):
        raise run.GuestError("an adapter is already attached: detach it first")
    if run._machine_of(sdir).get("layout", 1) < 2:
        raise run.GuestError("this guest was started without a USB 2.0 bus: stop and start it")


def adapter_attach(sdir, fps=15, audio=True, idr_delay=0.0):
    check_free(sdir)
    p = adapter_paths(sdir)
    cmd = [sys.executable, ADAPTER_SIM, "--sock", p["sock"], "--ctl", p["ctl"], "--log", p["jsonl"],
           "--clips", os.path.join(sdir, "cpc200-clips"), "--fps", str(fps),
           "--idr-delay", str(idr_delay)]
    if not audio:
        cmd.append("--no-audio")
    for k in ("sock", "ctl", "jsonl"):
        if os.path.exists(p[k]):
            os.unlink(p[k])
    proc = subprocess.Popen(cmd, stdout=open(p["stderr"], "w"), stderr=subprocess.STDOUT,
                            start_new_session=True)
    state = {"kind": "sim", "id": "cpc200", "chardev": True, "match": "cpc200_sim.py", "pid": proc.pid, "fps": fps, "audio": audio}
    end = time.time() + 60              # the first run encodes the two clips
    while not os.path.exists(p["ctl"]):
        if proc.poll() is not None or time.time() > end:
            run.kill_helper(state)
            raise run.GuestError("the simulated adapter did not start: %s" % (
                open(p["stderr"]).read().strip()[-300:] or "no output"))
        time.sleep(0.1)
    try:
        run.qmp_ok(sdir, "chardev-add", {"id": "cpc200", "backend": {"type": "socket", "data": {
            "addr": {"type": "unix", "data": {"path": p["sock"]}}, "server": False}}})
        run.qmp_ok(sdir, "device_add", {"driver": "usb-redir", "id": "cpc200", "bus": "ehci0.0", "port": "2",
                                     "chardev": "cpc200"})
    except run.GuestError as e:
        run.qmp(sdir, [("chardev-remove", {"id": "cpc200"})])
        run.kill_helper(state)
        if "usb-redir" in str(e):
            raise run.GuestError("%s: %s" % (e, HINT))
        raise
    run.set_attached(sdir, state)
    return state


adapter_detach = run.detach

CONTROLS = ("status", "plug", "unplug", "host-ui", "mic-on", "mic-off", "nav-on", "nav-off", "voice-on", "voice-off", "duck", "unduck")


def adapter_ctl(sdir, word):
    """One of CONTROLS -> the simulator's reply."""
    state = run.attached(sdir)
    if not state:
        return {"ok": word == "status", "attached": False}
    if state["kind"] != "sim":
        if word == "status":
            return dict(state, ok=True, attached=True)
        raise run.GuestError("%s is for the simulated adapter" % word)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(adapter_paths(sdir)["ctl"])
    s.sendall(word.encode() + b"\n")
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    return dict(json.loads(data), kind="sim")


def adapter_events(sdir):
    """What the simulator recorded since it was attached: one dict per JSON line."""
    try:
        lines = open(adapter_paths(sdir)["jsonl"]).read().splitlines()
    except OSError:
        return []
    return [json.loads(l) for l in lines if l.endswith("}")]
