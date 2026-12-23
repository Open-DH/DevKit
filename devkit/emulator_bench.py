# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""genesisctl emulator bench: how fast the QEMU virtual head unit is on this computer.

Numbers describe this host and the software renderer. They say nothing about
real hardware.
For each app: launch to window, frame rate and CPU while drawing, memory, and the time
from a HOME press to the factory screen. For the machine: idle CPU, serial-shell round
trip, touch round trip through the guest's input layer, deploy speed.
"""
from __future__ import print_function

import json
import os
import re
import statistics
import time

from . import emulator_test as et

DEFAULT_APPS = ["hello"]
STATS = re.compile(r"stats fps=([\d.]+) cpu=(\d+)% rss=(\d+)K")


def host_ticks(pid):
    f = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()
    return int(f[11]) + int(f[12])


def host_cpu(pid, seconds):
    """CPU of the QEMU process in % of one host core."""
    hz = os.sysconf("SC_CLK_TCK")
    a, t = host_ticks(pid), time.time()
    time.sleep(seconds)
    return round(100.0 * (host_ticks(pid) - a) / hz / (time.time() - t), 1)


def host_rss_mb(pid):
    m = re.search(r"VmRSS:\s+(\d+)", open("/proc/%d/status" % pid).read())
    return int(m.group(1)) // 1024 if m else None


def med(xs):
    return round(statistics.median(xs), 3) if xs else None


def bench_app(g, prof, pairs, qemu_pid, seconds, scale):
    prof = dict(prof)
    if prof["gl"] == "soft":
        prof["env"] = (prof["env"] + " OPENDH_EGL_STATS=1 OPENDH_EGL_SCALE=%d" % scale).strip()
    app = et.App(g, prof)
    t = time.time()
    g.run("mkdir -p %s; killall %s 2>/dev/null; true" % (et.q(prof["cwd"]), et.q(app.name)))
    g.push(pairs)
    out = {"app": prof["id"], "gl": prof["gl"], "scale": scale if prof["gl"] == "soft" else None,
           "deploy_s": round(time.time() - t, 2), "deploy_kb": sum(os.path.getsize(p[0]) for p in pairs) // 1024}
    g.run("rm -f %s; %s" % (app.log, prof["pre"] or "true"))
    t = time.time()
    app.launch()
    w, _ = app.wait_window()
    out["launch_to_window_s"] = round(time.time() - t, 2) if w else None
    if not w:
        out["error"] = "no window: " + " | ".join(app.tail(3))
        app.stop()
        return out
    time.sleep(3)
    pid = app.pid()
    a = g.cpu_ticks(pid)
    t = time.time()
    out["host_cpu_pct"] = host_cpu(qemu_pid, seconds)
    b = g.cpu_ticks(pid)
    if a is not None and b is not None:
        out["guest_cpu_pct"] = round(100.0 * (b - a) / 100.0 / (time.time() - t), 1)
    m = re.search(r"VmRSS:\s+(\d+)", g.out("cat /proc/%d/status" % pid))
    out["rss_mb"] = round(int(m.group(1)) / 1024.0, 1) if m else None
    fps = [float(x[0]) for x in STATS.findall("\n".join(app.tail(60)))]
    if fps:
        out["fps"] = med(fps[1:] or fps)
        out["fps_min"] = min(fps[1:] or fps)
    t = time.time()
    g.key("home", hold=0.05, gap=0)
    gone, _ = app.wait_gone(10)
    out["home_to_factory_s"] = round(time.time() - t, 2) if gone else None
    app.stop()
    return out


def run(eng, sdir, args, emit):
    qemu = json.load(open(os.path.join(sdir, "run.json")))
    pid = qemu["pid"]
    rr = et.Runner(eng, sdir, args, emit)
    g = rr.g
    rep = {"label": "QEMU / SIMULATED; host-specific", "machine": qemu["machine"], "headless": qemu["headless"],
           "host": {"cpus": os.cpu_count(), "load": os.getloadavg()[0]}, "apps": []}
    try:
        rr.prepare_isolation()
        rr.ensure_home()
        time.sleep(3)
        rep["idle_host_cpu_pct"] = host_cpu(pid, 8)
        rep["qemu_rss_mb"] = host_rss_mb(pid)
        m = re.search(r"MemTotal:\s+(\d+).*?MemFree:\s+(\d+).*?Buffers:\s+(\d+).*?Cached:\s+(\d+)",
                      g.out("cat /proc/meminfo"), re.S)
        if m:
            tot, free, buf, cache = [int(x) // 1024 for x in m.groups()]
            rep["guest_used_mb"], rep["guest_total_mb"] = tot - free - buf - cache, tot
        rt = []
        for _ in range(10):
            t = time.time()
            g.out("true")
            rt.append(time.time() - t)
        rep["shell_round_trip_s"] = med(rt)
        emit("idle: QEMU %.0f%% of a core, %s MB; guest uses %s of %s MB; shell %.0f ms" % (
            rep["idle_host_cpu_pct"], rep["qemu_rss_mb"], rep.get("guest_used_mb"), rep.get("guest_total_mb"),
            1000 * rep["shell_round_trip_s"]))
        for path in et.profile_paths(list(args.app or DEFAULT_APPS)).values():
            prof = et.load_profile(path)
            pairs = et.stage_pairs(prof, args.build, g.asset_root)
            for scale in (args.gl_scale or [1]) if prof["gl"] == "soft" else [1]:
                if prof["gl"] == "soft":
                    from . import emulator
                    emulator._gles_ensure(g.shell(), 60)
                r = bench_app(g, prof, pairs, pid, args.seconds, scale)
                rep["apps"].append(r)
                emit("%-20s scale %s: window %ss, fps %s, app CPU %s%%, host %s%%, %s MB, HOME %ss%s" % (
                    r["app"], r["scale"] or "-", r.get("launch_to_window_s"), r.get("fps"), r.get("guest_cpu_pct"),
                    r.get("host_cpu_pct"), r.get("rss_mb"), r.get("home_to_factory_s"),
                    " ERROR " + r["error"] if r.get("error") else ""))
                rr.ensure_home()
        if rr.snapshots:
            rr.restore()
    finally:
        g.close()
    rep["report"] = os.path.join(rr.r.root, "bench.json")
    os.makedirs(rr.r.root, exist_ok=True)
    json.dump(rep, open(rep["report"], "w"), indent=1, sort_keys=True)
    return rep
