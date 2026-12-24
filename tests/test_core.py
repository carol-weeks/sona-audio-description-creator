# Tests for Sona Audio Description Creator. Copyright (C) 2026 Carol and Josh (jhdrummer3). AGPL-3.0-or-later.
# Uses a made-up movie and a stand-in AI, so no internet and no cost.
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
T = tempfile.mkdtemp(prefix="smd-test-")
os.environ["XDG_DATA_HOME"] = os.path.join(T, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(T, "config")
assert os.environ["XDG_DATA_HOME"].startswith(tempfile.gettempdir())

import describer_core as core  # noqa: E402

fails = 0


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


# ---- pure helpers
check(core.fmt_time(75) == "1:15", "time format")
check(core.fmt_time(3725, True) == "1 hour 2 minutes 5 seconds", "spoken time")
check(abs(core.parse_srt_time("01:02:03,450") - 3723.45) < 1e-6, "srt time parse")
subs = core.parse_srt("1\n00:00:01,000 --> 00:00:03,000\n<i>Hello</i> there\n\n2\n00:00:10,000 --> 00:00:12,500\nBye\n")
check(subs == [(1.0, 3.0, "Hello there"), (10.0, 12.5, "Bye")], "srt parse")
gaps = core.find_gaps(subs, 40.0, 2.0)
check(gaps == [(3.0, 10.0), (12.5, 40.0)], "gaps between speech")
slots = core.plan_slots(gaps, [20.0], 15.0, "medium")
check(len(slots) == 3 and slots[0]["start"] == 3.0, "long gap split into slots: %d" % len(slots))
check(all(1 <= len(s["frames"]) <= 4 for s in slots), "frames per slot")
check(slots[0]["words"] <= core.DETAIL_WORDS["medium"], "word budget capped")
check(core.clean_description("SKIP", 10) == "", "SKIP means nothing to say")
check(core.clean_description("The scene shows a test pattern.", 10) == "A test pattern.", "drop 'the scene shows'")
check(core.clean_description("We see a dog.", 10) == "A dog.", "drop 'we see'")
check(core.clean_description('Description: "A dog runs."', 10) == "A dog runs.", "clean description")
long_text = " ".join(["word"] * 40) + ". More words here."
check(len(core.clean_description(long_text, 10).split()) <= 18, "too long description cut")
before, after = core.dialogue_near(subs, 3.0, 10.0)
check(before == "Hello there" and after == "Bye", "dialogue nearby")
p = core.build_prompt(slots[0], "Anna has red hair.", ["A house."], before, after)
check("Anna" in p and "at most" in p, "prompt has notes and word limit")
cost = core.estimate_cost(slots, "claude-opus-5-5")
check(0 < cost < 1, "cost estimate %.4f" % cost)

# ---- settings are private
s = core.load_settings()
s["api_key"] = "test-key"
core.save_settings(s)
mode = os.stat(os.path.join(core.config_dir(), "settings.json")).st_mode & 0o777
check(mode == 0o600, "settings file only readable by the owner")
check(core.load_settings()["api_key"] == "test-key", "settings saved")

# ---- a real (tiny) movie, described by a stand-in AI, then mixed
ffmpeg = core.tool("ffmpeg")
if not shutil.which(ffmpeg):
    print("skip movie tests: no ffmpeg")
else:
    movie = os.path.join(T, "Test Movie.mp4")
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=24",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=24", "-c:v", "mpeg4", "-c:a", "aac",
                    "-shortest", movie], check=True)
    with open(os.path.join(T, "Test Movie.srt"), "w") as f:
        f.write("1\n00:00:00,500 --> 00:00:02,000\nHi.\n\n2\n00:00:09,000 --> 00:00:10,000\nLook!\n")

    class FakeEngine:
        name = "Stand-in"
        calls = 0

        def __init__(self, *a, **k):
            pass

        def describe(self, images, prompt):
            FakeEngine.calls += 1
            assert images and images[0][:2] == b"\xff\xd8", "pictures are JPEG"
            return "A colorful test pattern %d fills the screen." % FakeEngine.calls

        def cost(self):
            return 0.01

    core.ClaudeEngine = FakeEngine
    proj = core.load_project(movie)
    proj["notes"] = "Only a test."
    settings = dict(core.DEFAULTS, engine="claude")
    result = {}
    seen = []
    done = threading.Event()
    job = core.Describer(proj, settings, lambda f, m: seen.append(f),
                         lambda ok, msg: (result.update(ok=ok, msg=msg), done.set()),
                         ask_cost=lambda n, d: True)
    job.start()
    done.wait(120)
    check(result.get("ok"), "describing finished: %s" % result.get("msg"))
    check(proj["speech_source"] == "subtitle file", "used the subtitle file")
    n = len(core.described(proj))
    check(n >= 2, "descriptions made: %d" % n)
    check(seen and seen[-1] == 1.0, "progress reached 100 percent")
    check(os.path.exists(core.project_path(movie)), "project saved")
    check(core.load_project(movie)["notes"] == "Only a test.", "notes saved")
    check("A colorful test pattern" in core.to_text(proj), "text export")
    check(core.to_srt(proj).startswith("1\n00:00:"), "srt export")
    check(core.to_vtt(proj).startswith("WEBVTT"), "vtt export")

    # Resume: nothing left to do, so the AI is not asked again.
    before_calls = FakeEngine.calls
    done.clear()
    job = core.Describer(proj, settings, lambda f, m: None, lambda ok, msg: done.set())
    job.start()
    done.wait(60)
    check(FakeEngine.calls == before_calls, "going on does not describe twice")

    # Stand-in voice: a short tone, in the 24-bit 48 kHz stereo format.
    def fake_speak(text, st, cancel=None):
        out = os.path.join(T, "tone%d.wav" % (abs(hash(text)) % 10000))
        subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=800:duration=1.5",
                        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", out], check=True)
        return out, 1.5
    core.speak_to_wav = fake_speak

    lines = core.narration_concat([{"start": 3.0, "wav": "/a.wav", "spoken": 2.0},
                                   {"start": 4.0, "wav": "/b.wav", "spoken": 1.0}], 70.0)
    check("outpoint 3.1000" in lines and lines.count("/a.wav") == 1, "narration starts in the gap")
    check("outpoint 60.0000" in lines, "long silence split into pieces")

    for fmt in ("mkv", "mp4"):
        out = os.path.join(T, "described." + fmt)
        st = dict(settings, export_format=fmt)
        core.export_movie(proj, st, out, lambda f, m: None, threading.Event())
        info = json.loads(subprocess.run([core.tool("ffprobe"), "-v", "error", "-print_format", "json",
                                          "-show_streams", "-show_format", out],
                                         capture_output=True, check=True).stdout)
        kinds = [x["codec_type"] for x in info["streams"]]
        check(kinds.count("audio") == 2 and "subtitle" in kinds, "%s has 2 sound tracks and text" % fmt)
        a0 = [x for x in info["streams"] if x["codec_type"] == "audio"][0]
        check(a0["sample_rate"] == "48000" and a0["channels"] == 2, "%s described sound is 48 kHz stereo" % fmt)
        if fmt == "mkv":
            check(a0["codec_name"] == "flac" and a0.get("bits_per_raw_sample") == "24",
                  "mkv described sound is 24-bit FLAC")
        check(abs(float(info["format"]["duration"]) - 24) < 1.5, "%s length kept" % fmt)

shutil.rmtree(T, ignore_errors=True)
print("all passed" if not fails else "%d failed" % fails)
sys.exit(1 if fails else 0)
