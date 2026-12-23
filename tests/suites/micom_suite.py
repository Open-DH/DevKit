# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""The factory userspace against the stateful MICOM model, over the factory D-Bus interface.

    genesisctl emulator test --suite-file tests/suites/micom_suite.py

Factory: the kernel, micommanager and its D-Bus service. SIMULATED: the MICOM
(qemu/stubs/micom_model.py). It shows that requests and answers cross the factory userspace as
the firmware description says; it says nothing about the car's amplifier or microphone.
"""
from devkit.micom import Micom

NAME = "micom-model"
INTERFACE = 1


def run(ctx):
    ctx.label = "factory kernel and micommanager; SIMULATED MICOM model"
    m = Micom(ctx)
    m.control("reset")
    log = m.lines()                         # the log keeps earlier boots; this one starts at the last attach
    log = log[max(i for i, x in enumerate(log) if x.get("what") == "attached"):]
    first = log[0]
    ctx.check("the stub runs the model of the profile's country", bool(m.region_model())
              and first.get("model") == m.region_model(), {"want": m.region_model(), "attached": first})
    boot = [x for x in log if x["dir"] == "to-guest" and x["cmd"] == "8201"]
    ctx.check("the boot type went out with the firmware's six bytes", bool(boot) and len(boot[0]["payload"]) == 12,
              {"sent": boot[:1]})
    quiet = {}
    for x in log:
        if x["dir"] == "model" and x.get("unanswered"):
            quiet[x["cmd"]] = x["what"]
    ctx.observe("requests of the factory boot that get no answer", quiet)

    at = m.mark()
    rc, out = m.audio(274, 1, 1)
    ok = m.answered(at, "8112", "0101")
    sent = m.frames(at, "from-guest", "0112")
    ctx.check("a factory request opens mixing channel 01 and is answered", rc == 0 and bool(ok) and m.state()["mic_open"],
              {"rc": rc, "out": out[-200:], "sent": sent, "answered": ok})
    if ok and sent:
        ctx.measure("micom_mix_answer_ms", int(1000 * (ok[0][0] - sent[0][0])))
    at = m.mark()
    m.audio(274, 2, 1)
    m.answered(at, "8112", "0201")
    ctx.check("a phone call channel takes the voice path; the first owner is not told",
              m.state()["channels_open"] == ["02"] and not m.frames(at, "to-guest", "8112")[1:], m.state())
    at = m.mark()
    m.audio(274, 1, 0)
    m.answered(at, "8112", "0100")
    ctx.check("the first owner's late close ends the call's microphone too", not m.state()["mic_open"], m.state())
    at = m.mark()
    m.audio(274, 9, 1)
    m.audio(272, 0x41, 0)
    ok = m.answered(at, "8110", "4100")
    ctx.check("an unsupported channel gets no answer and does not hold up the next request",
              bool(ok) and not m.frames(at, "to-guest", "8112"), {"log": m.lines(at)[-8:]})
    m.control("fault 8112 drop 1")
    at = m.mark()
    m.audio(274, 0x70, 1)
    m.audio(274, 0x70, 0)
    ok = m.answered(at, "8112", "7000")
    ctx.check("after one lost answer the factory service still passes the next one", bool(ok)
              and [f[2] for f in m.frames(at, "to-guest", "8112")] == ["7000"],
              {"answers": m.frames(at, "to-guest", "8112")})
    ctx.check("UISH and micommanager are still running", bool(ctx.pids("UIStateManagerDaemon"))
              and bool(ctx.out("pgrep -f micommanager; true").strip()), {})
