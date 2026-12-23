#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 OpenDH Contributors
# SPDX-License-Identifier: Apache-2.0
# opendh-qemu-gst-launch: QEMU virtual head unit only. Python 2.6, ctypes GStreamer 0.10.
#
# Stands in for /usr/bin/gst-launch-0.10 on the PATH of an app that decodes H.264
# with the factory's hardware elements. QEMU has no EMGD: MixVideoDecoderH264 and
# MixVideoSink cannot open. This runs the same pipeline with the factory's own
# software decoder and X sink, drawing into the same window (the WID argument):
#
#   MixVideoDecoderH264 ! MixVideoSink WID=n
#     -> ffdec_h264 ! ffmpegcolorspace ! videoscale ! ximagesink (window n)
#
# Any other command line goes to the real gst-launch-0.10 unchanged. SIMULATED video
# output: the EMGD overlay plane (which survives an unmap on the head unit), its timing and
# its geometry rules are not reproduced, so overlay defects cannot be seen here.
import ctypes
import os
import signal
import sys

REAL = "/usr/bin/gst-launch-0.10"
GST_STATE_NULL, GST_STATE_PLAYING = 1, 4
GST_MESSAGE_EOS, GST_MESSAGE_ERROR = 1, 2


def translate(argv):
    """(pipeline string, window id) or None when no hardware element is named."""
    if "MixVideoSink" not in argv:
        return None
    words, wid = [], None
    for a in argv:
        if a.startswith("WID="):
            wid = int(a[4:], 0)
        elif a == "MixVideoDecoderH264":
            words.append("ffdec_h264")
        elif a == "MixVideoSink":
            words += ["ffmpegcolorspace", "!", "videoscale", "!",
                      "ximagesink", "name=opendhsink", "sync=false"]
        else:
            words.append(a)
    return " ".join(words), wid


def say(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def main(argv):
    plan = translate(argv)
    if plan is None:
        os.execv(REAL, [REAL] + argv)
    pipeline, wid = plan
    say("opendh-qemu-gst-launch: SIMULATED video output: %s (window %s)" % (pipeline, wid))
    gst = ctypes.CDLL("libgstreamer-0.10.so.0", ctypes.RTLD_GLOBAL)
    itf = ctypes.CDLL("libgstinterfaces-0.10.so.0")
    p = ctypes.c_void_p
    for name in ("gst_parse_launch", "gst_bin_get_by_name", "gst_element_get_bus",
                 "gst_bus_timed_pop_filtered"):
        getattr(gst, name).restype = p
    gst.gst_init(None, None)
    err = p()
    pipe = gst.gst_parse_launch(pipeline, ctypes.byref(err))
    if not pipe or err:
        say("ERROR: pipeline could not be constructed")
        return 1
    pipe = p(pipe)
    if wid is not None:
        itf.gst_x_overlay_set_xwindow_id(p(gst.gst_bin_get_by_name(pipe, "opendhsink")),
                                         ctypes.c_ulong(wid))
    say("Setting pipeline to PLAYING ...")
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    gst.gst_element_set_state(pipe, GST_STATE_PLAYING)
    bus = p(gst.gst_element_get_bus(pipe))
    msg = gst.gst_bus_timed_pop_filtered(bus, ctypes.c_uint64(0xffffffffffffffff),
                                         GST_MESSAGE_EOS | GST_MESSAGE_ERROR)
    say("Got EOS or ERROR from the pipeline (message %s)" % (msg and "present" or "none"))
    gst.gst_element_set_state(pipe, GST_STATE_NULL)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
