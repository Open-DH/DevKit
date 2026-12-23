# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
"""The stateful MICOM model behind the emulator's stub. Host only, SIMULATED.

Expected lengths, order and timing come from the MICOM image and from bus captures; see the
evidence fields in qemu/stubs/micom/na-2015.json."""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import types
import unittest

from devkit import emulator
from devkit.micom import Micom

STUBS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "qemu", "stubs")
sys.path.insert(0, STUBS)
import micom_model  # noqa: E402
import micom_stub  # noqa: E402


class Base(unittest.TestCase):
    firmware = "na-2015"

    def setUp(self):
        self.m = micom_model.MicomModel(micom_model.load_firmware(self.firmware))
        self.now = 100.0

    def ask(self, cmd, payload="", wait=1.0):
        """One request, then everything that is due `wait` seconds later: [(cmd, hex)]."""
        self.m.request(cmd, bytes.fromhex(payload), self.now)
        self.now += wait
        return [("%04x" % c, p.hex()) for c, p, _ in self.m.due(self.now)]

    def why(self):
        return self.m.trace[-1]["what"]


class RequestTest(Base):
    def test_reply_lengths_match_the_firmware(self):
        for cmd, payload, size in ((0x0201, "", 6), (0x0202, "", 3), (0x0203, "", 26), (0x0204, "", 9),
                                   (0x0205, "", 64), (0x0210, "", 16), (0x0211, "", 52), (0x0212, "", 8),
                                   (0x0220, "01", 18), (0x0220, "02", 18), (0x0220, "03", 5), (0x0220, "0f", 23),
                                   (0x0221, "06", 137), (0x0221, "02", 127), (0x0240, "", 4), (0x0250, "", 1),
                                   (0x0260, "", 13), (0x0290, "", 12), (0x0291, "", 7), (0x0293, "", 1),
                                   (0x029d, "", 2), (0x029f, "", 4), (0x02a0, "", 6), (0x02a3, "00", 4),
                                   (0x02a7, "", 5), (0x02ae, "", 1),
                                   (0x0270, "", 15), (0x0292, "", 6), (0x0294, "001020", 35)):
            got = self.ask(cmd, payload)
            self.assertEqual([(c, len(p) // 2) for c, p in got], [("%04x" % (cmd | 0x8000), size)], hex(cmd))

    def test_factory_startup_order_is_answered(self):
        """The factory asks for its status before the boot type (0201). Withholding those answers
        kept the emulated head unit from ever showing HOME."""
        for cmd in (0x0204, 0x0293, 0x0202, 0x0201, 0x0203):
            self.assertEqual([c for c, _ in self.ask(cmd, "")], ["%04x" % (cmd | 0x8000)], hex(cmd))

    def test_stored_values_come_back(self):
        self.assertEqual(self.ask(0x0119, "0102030405060708"), [])
        self.assertEqual(self.ask(0x0212), [("8212", "0102030405060708")])
        self.assertEqual(self.ask(0x0197, "05"), [])
        self.assertEqual(self.ask(0x0293), [("8293", "05")])
        self.ask(0x019d, "02")
        self.ask(0x019d, "03")                      # above the limit: ignored
        self.assertEqual(self.ask(0x029d), [("829d", "0200")])
        self.ask(0x01a3, "00aabbcc")
        self.assertEqual(self.ask(0x02a3, "07"), [("82a3", "07aabbcc")])

    def test_user_memory_keeps_what_was_written(self):
        self.assertEqual(self.ask(0x0195, "012003aabbcc"), [])
        self.assertEqual(self.ask(0x0294, "011f05"), [("8294", "011f05" + "00aabbcc00")])
        self.ask(0x01a7, "0102ff04")                # levels stop at 0b
        self.assertEqual(self.ask(0x02a7), [("82a7", "0001020b04")])

    def test_watchdog_is_fed_and_never_answered(self):
        self.assertEqual(self.ask(0x019a), [])
        self.assertEqual(self.m.watchdog, 100.0)
        self.assertNotIn("019a", self.m.unanswered)

    def test_requests_without_an_answer_say_why(self):
        for cmd, payload, why in ((0x0206, "", "no handler, so the MICOM never answers"),
                                  (0x0220, "07", "no answer in this firmware"),
                                  (0x0191, "01", "the model does not"),
                                  (0x0207, "", "no handler in this firmware"),
                                  (0x1111, "", "outside the command groups")):
            self.assertEqual(self.ask(cmd, payload), [])
            self.assertIn(why, self.why())
            self.assertIn("%04x" % cmd, self.m.state()["unanswered"])

    def test_every_fact_names_its_evidence(self):
        fw = micom_model.load_firmware("na-2015")
        for name, c in fw["commands"].items():
            self.assertTrue(c["evidence"] and c["what"], name)
            self.assertIn(c["label"], ("PROVEN", "STRONGLY SUPPORTED", "PLAUSIBLE"), name)
            self.assertNotIn(name, fw["handled_not_modelled"])
        for name, r in fw["registers"].items():
            self.assertTrue(r["what"], name)


class AudioTest(Base):
    def test_carplay_voice_opens_the_microphone_and_answers_in_time(self):
        self.m.request(0x0112, b"\x01\x01", 0.0)
        self.assertEqual(self.m.due(0.14), [])
        self.assertEqual([(c, p) for c, p, _ in self.m.due(0.182)], [(0x8112, b"\x01\x01")])  # in the car: 158-182 ms
        s = self.m.state()
        self.assertEqual((s["mic_open"], s["main_muted"], s["mix_muted"], s["channels_open"]), (True, True, False, ["01"]))

    def test_source_change_during_voice_keeps_the_microphone(self):
        self.ask(0x0112, "0101")
        self.assertEqual(self.ask(0x0110, "4100"), [("8110", "4100")])
        self.assertTrue(self.m.state()["mic_open"])

    def test_source_change_after_voice_ends_the_mute(self):
        self.ask(0x0112, "0101")
        self.ask(0x0112, "0100")
        self.assertFalse(self.m.state()["mic_open"])
        self.assertTrue(self.m.state()["main_muted"])
        self.ask(0x0110, "4100")
        self.assertFalse(self.m.state()["main_muted"])

    def test_a_second_owner_drops_the_first_without_telling_it(self):
        self.ask(0x0112, "0101")
        self.assertEqual(self.ask(0x0112, "0201"), [("8112", "0201")])
        self.assertEqual(self.m.state()["channels_open"], ["02"])
        self.ask(0x0112, "0100")                    # the late close of the first owner
        self.assertEqual(self.m.state()["channels_open"], [])
        self.assertFalse(self.m.state()["mic_open"])

    def test_navigation_alert_leaves_the_gate_but_mutes_voice_when_it_ends(self):
        self.ask(0x0112, "0101")
        self.ask(0x0112, "7001")
        self.assertTrue(self.m.state()["mic_open"])
        self.ask(0x0112, "7000")
        s = self.m.state()
        self.assertEqual((s["mic_open"], s["mix_muted"], s["channels_open"]), (True, True, ["01"]))

    def test_alert_sounds_close_the_microphone(self):
        self.ask(0x0112, "0101")
        self.ask(0x0112, "3001")
        self.assertFalse(self.m.state()["mic_open"])

    def test_unsupported_channel_gets_no_answer_and_changes_nothing(self):
        before = self.m.state()["channels_open"]
        self.assertEqual(self.ask(0x0112, "0901"), [])
        self.assertIn("not supported", self.why())
        self.assertEqual(self.m.state()["channels_open"], before)

    def test_requests_wait_their_turn_and_are_answered_in_order(self):
        for p in (b"\x01\x01", b"\x01\x00"):
            self.m.request(0x0112, p, 0.0)
        self.m.request(0x0110, b"\x41\x00", 0.0)
        self.assertEqual([p for _, p, _ in self.m.due(0.2)], [b"\x01\x01"])
        self.assertEqual([p for _, p, _ in self.m.due(2.0)], [b"\x01\x00", b"\x41\x00"])

    def test_audio_not_ready_drops_requests(self):
        self.m.configure({"audio_ready": False})
        self.assertEqual(self.ask(0x0112, "0101"), [])
        self.assertIn("audio is not ready", self.why())

    def test_queue_limit(self):
        for _ in range(60):
            self.m.request(0x0112, b"\x01\x01", 0.0)
        self.assertEqual(self.m.state()["audio_queued"], 49)
        self.assertEqual(self.why(), "audio queue full")

    def test_microphone_command_does_nothing_on_this_firmware(self):
        self.ask(0x0165, "01")
        self.assertFalse(self.m.state()["mic_open"])
        self.assertIn("EMPTY", self.why())

    def test_faults(self):
        self.m.fault("8112", "drop")
        self.assertEqual(self.ask(0x0112, "0101"), [])
        self.assertTrue(self.m.state()["mic_open"])  # the request worked, only its answer is lost
        self.m.fault("8112", "delay", 1, 2.0)
        self.assertEqual(self.ask(0x0112, "0100", 1.0), [])
        self.now += 2
        self.assertEqual(len(self.m.due(self.now)), 1)
        self.m.fault("8211", "truncate")
        self.assertEqual(len(self.ask(0x0211)[0][1]) // 2, 51)
        with self.assertRaises(ValueError):
            self.m.fault("8112", "explode")

    def test_same_requests_give_the_same_trace(self):
        def run():
            m = micom_model.MicomModel(micom_model.load_firmware("na-2015"))
            for i, p in enumerate(("0101", "7001", "7000", "0201", "0100", "0200")):
                m.request(0x0112, bytes.fromhex(p), i * 0.3)
            return m.due(10.0), m.trace, m.state()
        self.assertEqual(run(), run())


class KoreanTest(Base):
    firmware = "kor-2015"

    def test_microphone_command_works_there(self):
        self.ask(0x0165, "01")
        self.assertTrue(self.m.state()["mic_open"])
        self.ask(0x0165, "00")
        self.assertFalse(self.m.state()["mic_open"])


class MiddleEastTest(KoreanTest):
    """The Gulf image has the working 0165 too; the region is a fact about the firmware, not a copy."""
    firmware = "mes-2015"

    def test_region_differs_from_the_others(self):
        options = {n: micom_model.load_firmware(n)["registers"]["option"]["value"][2:4]
                   for n in ("na-2015", "kor-2015", "mes-2015")}
        self.assertEqual(options, {"na-2015": "01", "kor-2015": "00", "mes-2015": "04"})


class StubTest(unittest.TestCase):
    """The stub process, over real sockets."""
    def start(self, *extra):
        self.d = tempfile.TemporaryDirectory(prefix="micom-model-")
        self.addCleanup(self.d.cleanup)
        path = lambda n: os.path.join(self.d.name, n)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(srv.close)
        srv.bind(path("g.sock"))
        srv.listen(1)
        srv.settimeout(10)
        self.log, self.ctl = path("log.jsonl"), path("g.ctl")
        proc = subprocess.Popen([sys.executable, os.path.join(STUBS, "micom_stub.py"), "--sock", path("g.sock"),
                                 "--ctl", self.ctl, "--log", self.log,
                                 "--rules", os.path.join(STUBS, "micom_rules.json")] + list(extra))
        self.addCleanup(lambda: (proc.terminate(), proc.wait(5)))
        self.guest, _ = srv.accept()
        self.addCleanup(self.guest.close)

    def talk(self, frames, seconds=1.0):
        for f in frames:
            self.guest.sendall(bytes.fromhex(f))
        out, buf, end = [], bytearray(), time.time() + seconds
        while time.time() < end:
            self.guest.settimeout(max(0.01, end - time.time()))
            try:
                buf += self.guest.recv(4096)
            except socket.timeout:
                break
            out += ["%04x %s" % (c, p.hex()) for c, p in micom_stub.tokenize(buf)]
        return out

    def control(self, line):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.ctl)
        s.sendall(line.encode() + b"\n")
        s.shutdown(socket.SHUT_WR)
        reply = s.recv(200).decode()
        s.close()
        return reply

    def test_shipped_rules_use_the_model(self):
        self.start()
        got = self.talk(["02010000", "0212000101", "011200020101"])
        self.assertEqual(got, ["8201 000100000000", "8212 0000000000000000", "8112 0101"])
        self.assertEqual(self.control("state"), "ok\n")
        with open(self.log) as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual(lines[0]["model"], "na-2015")
        self.assertTrue([x for x in lines if x["dir"] == "state"][-1]["state"]["mic_open"])
        self.assertEqual(self.control("reset"), "ok\n")
        self.assertEqual(self.control("state"), "ok\n")
        with open(self.log) as f:
            self.assertFalse(json.loads(f.readlines()[-1])["state"]["mic_open"])
        self.assertIn("microphone gate opens", [x.get("what") for x in lines if x["dir"] == "model"])

    def test_rules_still_answer_without_the_model(self):
        self.start("--model", "none")
        self.assertEqual(self.talk(["02010000"], 0.5), ["8201 00010000"])
        self.assertTrue(self.control("state").startswith("error"))

    def test_scenario_state_and_faults_reach_the_model(self):
        self.start("--scenario", "logic-on")
        self.assertEqual(self.talk(["02010000"], 0.5), ["8201 001100000000"])

    def test_missing_answer_scenario(self):
        self.start("--scenario", "audio-ack-missing", "--booted")
        self.assertEqual(self.talk(["011200020101"], 0.6), [])
        self.assertEqual(self.control("fault 8212 drop"), "ok\n")
        self.assertEqual(self.talk(["02120000"], 0.4), [])

    def test_a_scenario_rule_beats_the_model(self):
        path = os.path.join(tempfile.mkdtemp(prefix="micom-sc-"), "own.json")
        with open(path, "w") as f:
            json.dump({"name": "own", "rules": [{"on": "0293", "reply": [["8293", "09"]]}]}, f)
        self.start("--scenario", path, "--booted")
        self.assertEqual(self.talk(["02930000"], 0.4), ["8293 09"])


class SuiteHelper(unittest.TestCase):
    def test_a_suite_expects_the_model_of_its_profile(self):
        ctx = types.SimpleNamespace(_r=types.SimpleNamespace(
            sdir="/nonexistent", eng=emulator.Engine(), g=types.SimpleNamespace(profile=None)))
        for name, want in (("usa-sop-10.031", "na-2015"), ("kr-sop-10.065", "kor-2015"), ("gcc-sop-014", "mes-2015")):
            ctx._r.g.profile = name
            self.assertEqual(Micom(ctx).region_model(), want)


if __name__ == "__main__":
    unittest.main()
