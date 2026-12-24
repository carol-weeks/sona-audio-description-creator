# Sona Audio Description Creator - the working part (no windows here).
# Copyright (C) 2026 Carol and Josh (jhdrummer3)
# License: GNU AGPL version 3 or later. See LICENSE.
"""Turns a movie into audio description.

Steps: find when people talk (subtitles or Whisper), find the quiet gaps,
take pictures in each gap, ask an AI to describe them (Claude online or
Ollama offline), speak the descriptions (Piper or eSpeak) and either play
them with the movie or mix them into a new copy of the movie.
"""

import atexit
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import wave

APP_ID = "sona-audio-description-creator"
APP_NAME = "Sona Audio Description Creator"
VERSION = "1.0.0"
COPYRIGHT = "Copyright (C) 2026 Carol and Josh (jhdrummer3)"


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, APP_ID)


def data_dir():
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, APP_ID)


def tool(name):
    """Path of a helper program. MD_<NAME> overrides it (used by tests and Nix)."""
    env = os.environ.get("MD_" + name.upper().replace("-", "_"))
    return env or shutil.which(name) or name


# ---------------------------------------------------------------- settings

CLAUDE_MODELS = [
    ("claude-opus-5-5", "Claude Opus 5.5 (best descriptions)"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5 (good, about half the cost)"),
    ("claude-haiku-5-5", "Claude Haiku 5.5 (simplest, very cheap)"),
]
# Rough prices in dollars per million tokens: input, output.
CLAUDE_PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
OFFLINE_MODELS = [
    ("qwen2.5vl:3b", "Qwen 2.5 VL 3B (good, 3.2 GB download)"),
    ("gemma3:4b", "Gemma 3 4B (good, 3.3 GB download)"),
    ("moondream", "Moondream (fastest, simplest, 1.7 GB download)"),
    ("qwen2.5vl:7b", "Qwen 2.5 VL 7B (best offline, slow, 6 GB download)"),
]
# Models that only look at one picture at a time.
SINGLE_IMAGE_MODELS = ("moondream",)

DETAIL_WORDS = {"short": 14, "medium": 26, "detailed": 45}

DEFAULTS = {
    "engine": "claude",            # "claude" or "offline"
    "claude_model": "claude-opus-5-5",
    "api_key": "",
    "offline_model": "qwen2.5vl:3b",
    "detail": "medium",
    "min_gap": 2.0,                # shortest quiet gap worth describing, seconds
    "max_slot": 15.0,              # long quiet parts are split into pieces this long
    "extended": True,              # pause the movie when a description needs more time
    "voice": "piper",              # "piper" or "espeak"
    "speech_rate": 1.0,            # 1.0 normal, 1.2 faster
    "duck": 0.3,                   # movie volume while a description speaks
    "whisper_model": "base.en",
    "export_format": "mkv",        # "mkv" (24-bit FLAC sound) or "mp4" (for phones)
}


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(os.path.join(config_dir(), "settings.json")) as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    os.makedirs(config_dir(), exist_ok=True)
    path = os.path.join(config_dir(), "settings.json")
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, path)


class Cancelled(Exception):
    pass


class DescribeError(Exception):
    pass


# ---------------------------------------------------------------- time helpers

def fmt_time(sec, spoken=False):
    sec = max(0, int(round(sec)))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    if spoken:
        parts = []
        if h:
            parts.append("%d hour%s" % (h, "" if h == 1 else "s"))
        if m:
            parts.append("%d minute%s" % (m, "" if m == 1 else "s"))
        if s or not parts:
            parts.append("%d second%s" % (s, "" if s == 1 else "s"))
        return " ".join(parts)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def srt_time(sec):
    ms = int(round(max(0.0, sec) * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms % 3600000 // 60000, ms % 60000 // 1000, ms % 1000)


def parse_srt_time(t):
    t = t.strip().replace(".", ",")
    hms, _, ms = t.partition(",")
    parts = [int(x) for x in hms.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2] + int((ms or "0")[:3].ljust(3, "0")) / 1000.0


def parse_srt(text):
    """Subtitle text -> list of (start, end, words)."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        lines = [l for l in block.split("\n") if l.strip()]
        for i, line in enumerate(lines):
            m = re.match(r"\s*([\d:.,]+)\s*-->\s*([\d:.,]+)", line)
            if m:
                words = " ".join(lines[i + 1:])
                words = re.sub(r"<[^>]+>|\{[^}]+\}", "", words).strip()
                try:
                    out.append((parse_srt_time(m.group(1)), parse_srt_time(m.group(2)), words))
                except ValueError:
                    pass
                break
    out.sort()
    return out


# ---------------------------------------------------------------- planning

def find_gaps(speech, duration, min_gap):
    """Quiet times between speech. speech is a list of (start, end, text)."""
    gaps = []
    pos = 0.0
    for start, end, _ in sorted(speech):
        if start - pos >= min_gap:
            gaps.append((pos, start))
        pos = max(pos, end)
    if duration - pos >= min_gap:
        gaps.append((pos, duration))
    return gaps


def plan_slots(gaps, scenes, max_slot, detail, rate=1.0):
    """Split gaps into description slots, each with picture times."""
    words_per_sec = 2.6 * rate
    cap = DETAIL_WORDS.get(detail, 26)
    slots = []
    for g0, g1 in gaps:
        n = max(1, int((g1 - g0) // max_slot + (1 if (g1 - g0) % max_slot > max_slot / 3 else 0)))
        step = (g1 - g0) / n
        for i in range(n):
            a, b = g0 + i * step, g0 + (i + 1) * step
            inside = [t for t in scenes if a + 0.2 < t < b - 0.2]
            times = [a + 0.3, (a + b) / 2, b - 0.3] if b - a > 3 else [(a + b) / 2]
            for t in inside[:2]:
                times.append(t + 0.4)
            times = sorted(set(round(t, 2) for t in times))[:4]
            budget = int((b - a - 0.4) * words_per_sec)
            slots.append({
                "start": round(a, 2), "end": round(b, 2), "frames": times,
                "words": max(6, min(cap, budget)),
                "new_scene": bool(inside) or any(abs(t - a) < 1.0 for t in scenes),
                "text": None,
            })
    return slots


def dialogue_near(speech, t0, t1, before=20.0, after=10.0):
    said_before = [s[2] for s in speech if t0 - before <= s[1] <= t0 + 0.5 and s[2]]
    said_after = [s[2] for s in speech if t1 - 0.5 <= s[0] <= t1 + after and s[2]]
    return " ".join(said_before)[-400:], " ".join(said_after)[:300]


# ---------------------------------------------------------------- prompts

SYSTEM_PROMPT = """You write audio description for blind and low-vision people watching a movie.
You are given still pictures from a quiet moment in the film (no one is talking), plus what was said just before and after.
Describe what can be seen, the way a professional describer does:
- Present tense, plain words. Say who, what, where.
- Say only what can be seen. Do not guess at thoughts or explain the plot.
- Use a character's name only if the notes or the dialogue make it clear who they are; otherwise describe them briefly ("a tall man in a gray coat").
- Mention a new place, time of day or scene change first.
- Read out important text on screen (signs, letters, titles).
- Do not repeat what was said in the dialogue. Do not say "we see", "the picture shows" or "in this scene".
- Do not repeat earlier descriptions. If nothing new or important happens, answer with the single word SKIP.
Answer with the description only."""


def build_prompt(slot, notes, previous, said_before, said_after, simple=False):
    """simple=True is for small offline models: less context, a plain task at the end."""
    parts = []
    if notes.strip():
        parts.append("Notes about this movie from the viewer: " + notes.strip())
    if previous:
        parts.append("Earlier descriptions (do not repeat): " + " | ".join(previous[-(1 if simple else 3):]))
    if said_before:
        parts.append("Just said before this moment: \"%s\"" % said_before)
    if said_after:
        parts.append("Said right after: \"%s\"" % said_after)
    if slot.get("new_scene") and not simple:
        parts.append("This may be the start of a new scene; if the place changed, say where we are.")
    if simple:
        parts.append("Describe what is happening in this picture in one or two short sentences, "
                     "at most %d words." % slot["words"])
    else:
        parts.append("There are %.0f seconds of quiet. Describe what can be seen, in at most %d words."
                     % (slot["end"] - slot["start"], slot["words"]))
    return "\n".join(parts)


def clean_description(text, max_words):
    text = (text or "").strip().strip('"').strip()
    text = re.sub(r"^(description|audio description)\s*:\s*", "", text, flags=re.I)
    text = text.strip().strip('"').strip()
    m = re.match(r"^(?:in )?(?:this|the) (?:scene|image|picture|frame|shot)(?: shows| we see|,)?\s+(.)", text, flags=re.I)
    if m:
        text = m.group(1).upper() + text[m.end():]
    text = re.sub(r"^we see\s+(.)", lambda x: x.group(1).upper(), text, flags=re.I)
    text = re.sub(r"\s+", " ", text)
    if not text or re.fullmatch(r"\W*skip\W*", text, flags=re.I):
        return ""
    words = text.split(" ")
    if len(words) > max_words + 8:
        text = " ".join(words[:max_words + 8])
        cut = max(text.rfind(". "), text.rfind("! "), text.rfind("? "))
        text = text[:cut + 1] if cut > 20 else text.rstrip(",;") + "."
    return text


# ---------------------------------------------------------------- AI engines

class ClaudeEngine:
    name = "Claude"

    def __init__(self, model, api_key=""):
        import anthropic
        self.anthropic = anthropic
        key = api_key or None
        self.client = anthropic.Anthropic(api_key=key, max_retries=4, timeout=180.0) if key \
            else anthropic.Anthropic(max_retries=4, timeout=180.0)
        self.model = model
        self.used_in = 0
        self.used_out = 0

    def cost(self):
        pin, pout = CLAUDE_PRICES.get(self.model, (4.0, 20.0))
        return (self.used_in * pin + self.used_out * pout) / 1e6

    def describe(self, images, prompt):
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.standard_b64encode(img).decode()}}
                   for img in images]
        content.append({"type": "text", "text": prompt})
        kwargs = dict(
            model=self.model, max_tokens=4000, system=SYSTEM_PROMPT,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": content}],
        )
        a = self.anthropic
        try:
            if self.model in ("claude-opus-5-5", "claude-sonnet-5-5"):
                # If a safety check declines a scene, let the API retry it on another model.
                r = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                r = self.client.messages.create(**kwargs)
        except a.AuthenticationError:
            raise DescribeError("Claude did not accept the API key. Check it in Settings.")
        except a.PermissionDeniedError:
            raise DescribeError("This API key may not use %s." % self.model)
        except a.NotFoundError:
            raise DescribeError("Claude does not know the model %s." % self.model)
        except a.RateLimitError:
            raise DescribeError("Claude is busy or the account limit was reached. Try again later.")
        except a.BadRequestError as e:
            msg = str(getattr(e, "message", e))
            if "credit" in msg.lower() or "billing" in msg.lower():
                raise DescribeError("The Anthropic account is out of credit.")
            raise DescribeError("Claude could not read this request: " + msg[:200])
        except a.APIConnectionError:
            raise DescribeError("Could not reach Claude. Check the internet connection.")
        except a.APIStatusError as e:
            raise DescribeError("Claude had a problem (error %s). Try again later." % e.status_code)
        u = r.usage
        self.used_in += (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
        self.used_out += u.output_tokens or 0
        if r.stop_reason == "refusal":
            return ""
        return "".join(b.text for b in r.content if b.type == "text")


class OllamaServer:
    """Uses a running Ollama, or starts a private one and stops it again."""

    def __init__(self):
        self.proc = None
        self.url = os.environ.get("MD_OLLAMA_URL", "")

    @staticmethod
    def _alive(url):
        try:
            with urllib.request.urlopen(url + "/api/version", timeout=2) as r:
                return r.status == 200
        except OSError:
            return False

    def ensure(self, log=lambda m: None):
        if self.url and self._alive(self.url):
            return self.url
        if self._alive("http://127.0.0.1:11434"):
            self.url = "http://127.0.0.1:11434"
            return self.url
        port = 11487
        self.url = "http://127.0.0.1:%d" % port
        if self._alive(self.url):
            return self.url
        models = os.path.join(data_dir(), "ollama-models")
        os.makedirs(models, exist_ok=True)
        env = dict(os.environ, OLLAMA_HOST="127.0.0.1:%d" % port, OLLAMA_MODELS=models)
        logf = open(os.path.join(data_dir(), "ollama.log"), "ab")
        log("Starting the offline AI.")
        self.proc = subprocess.Popen([tool("ollama"), "serve"], env=env, stdout=logf,
                                     stderr=subprocess.STDOUT)
        atexit.register(self.stop)
        for _ in range(60):
            if self._alive(self.url):
                return self.url
            if self.proc.poll() is not None:
                break
            time.sleep(0.5)
        raise DescribeError("The offline AI (Ollama) did not start. See %s." % logf.name)

    def has_model(self, model):
        with urllib.request.urlopen(self.url + "/api/tags", timeout=10) as r:
            names = [m.get("name", "") for m in json.load(r).get("models", [])]
        want = model if ":" in model else model + ":latest"
        return want in names

    def pull(self, model, progress, cancel):
        req = urllib.request.Request(self.url + "/api/pull", data=json.dumps({"model": model}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            for line in r:
                if cancel.is_set():
                    raise Cancelled()
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("error"):
                    raise DescribeError("Could not download %s: %s" % (model, msg["error"]))
                if msg.get("total"):
                    progress(msg.get("completed", 0) / msg["total"])

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


class OllamaEngine:
    name = "Offline AI"

    def __init__(self, server, model):
        self.server = server
        self.model = model

    def cost(self):
        return 0.0

    def describe(self, images, prompt):
        # On a computer without a graphics card each picture costs minutes,
        # so the offline AI looks at the middle picture only.
        images = images[len(images) // 2:len(images) // 2 + 1]
        body = {
            "model": self.model, "stream": False, "keep_alive": "30m",
            "options": {"temperature": 0.2, "num_ctx": 4096, "num_predict": 120},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": prompt,
                          "images": [base64.b64encode(i).decode() for i in images]}],
        }
        req = urllib.request.Request(self.server.url + "/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                reply = json.load(r)
        except OSError as e:
            raise DescribeError("The offline AI stopped answering: %s" % e)
        if reply.get("error"):
            raise DescribeError("The offline AI had a problem: %s" % reply["error"])
        return reply.get("message", {}).get("content", "")


# ---------------------------------------------------------------- media

def run(cmd, cancel=None, **kw):
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    while True:
        try:
            out, err = p.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                p.kill()
                p.communicate()
                raise Cancelled()
    return p.returncode, out, err


def probe(path):
    rc, out, err = run([tool("ffprobe"), "-v", "error", "-print_format", "json",
                        "-show_format", "-show_streams", path])
    if rc != 0:
        raise DescribeError("This file could not be opened as a movie.")
    info = json.loads(out or b"{}")
    streams = info.get("streams", [])
    dur = float(info.get("format", {}).get("duration") or 0)
    return {
        "duration": dur,
        "video": any(s.get("codec_type") == "video" for s in streams),
        "audio": any(s.get("codec_type") == "audio" for s in streams),
        "subs": any(x.get("codec_type") == "subtitle" and x.get("codec_name") in
                    ("subrip", "ass", "ssa", "mov_text", "webvtt") for x in streams),
    }


def sidecar_subtitles(movie):
    base = os.path.splitext(movie)[0]
    for ext in (".srt", ".en.srt", ".eng.srt", ".vtt", ".en.vtt"):
        if os.path.exists(base + ext):
            return base + ext
    return None


def frame_jpeg(movie, t, width=768, cancel=None):
    rc, out, _ = run([tool("ffmpeg"), "-nostdin", "-v", "error", "-ss", "%.2f" % t, "-i", movie,
                      "-frames:v", "1", "-vf", "scale=%d:-2" % width, "-q:v", "4",
                      "-f", "image2", "-c:v", "mjpeg", "pipe:1"], cancel)
    return out if rc == 0 and out else None


def scene_changes(movie, cancel=None):
    rc, _, err = run([tool("ffmpeg"), "-nostdin", "-v", "info", "-skip_frame", "nokey", "-i", movie,
                      "-an", "-sn", "-vf", "scale=160:-2,select='gt(scene,0.3)',showinfo",
                      "-f", "null", "-"], cancel)
    return [float(m) for m in re.findall(rb"pts_time:([\d.]+)", err)]


def whisper_model_path(name):
    return os.path.join(data_dir(), "models", "ggml-%s.bin" % name)


def download(url, dest, progress, cancel):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "sona-audio-description-creator"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancel.is_set():
                f.close()
                os.unlink(tmp)
                raise Cancelled()
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total:
                progress(done / total)
    os.replace(tmp, dest)


def whisper_speech(movie, model, workdir, cancel):
    wav = os.path.join(workdir, "speech16k.wav")
    rc, _, err = run([tool("ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", movie, "-vn", "-ac", "1",
                      "-ar", "16000", "-c:a", "pcm_s16le", wav], cancel)
    if rc != 0:
        raise DescribeError("Could not read the movie's sound.")
    prefix = os.path.join(workdir, "speech")
    threads = str(max(1, (os.cpu_count() or 2) - 1))
    rc, _, err = run([tool("whisper-cli"), "-m", model, "-f", wav, "-t", threads, "-oj", "-of", prefix,
                      "-np"], cancel)
    if rc != 0 or not os.path.exists(prefix + ".json"):
        raise DescribeError("Whisper could not listen to the movie: %s" % err.decode(errors="replace")[-300:])
    with open(prefix + ".json") as f:
        data = json.load(f)
    out = []
    for seg in data.get("transcription", []):
        text = seg.get("text", "").strip()
        if not text or re.fullmatch(r"[\[(].*[\])]", text):   # [Music], (laughs)
            continue
        off = seg.get("offsets", {})
        out.append((off.get("from", 0) / 1000.0, off.get("to", 0) / 1000.0, text))
    return out


# ---------------------------------------------------------------- projects

def project_path(movie):
    st = os.stat(movie)
    key = hashlib.sha1(("%s|%d" % (os.path.abspath(movie), st.st_size)).encode()).hexdigest()[:16]
    return os.path.join(data_dir(), "projects", key + ".json")


def new_project(movie):
    return {"version": 1, "movie": os.path.abspath(movie), "title": os.path.splitext(os.path.basename(movie))[0],
            "notes": "", "duration": 0.0, "speech": None, "speech_source": "", "scenes": None,
            "slots": None, "engine": "", "cost": 0.0}


def load_project(movie):
    try:
        with open(project_path(movie)) as f:
            p = json.load(f)
        p["movie"] = os.path.abspath(movie)
        return p
    except (OSError, ValueError):
        return new_project(movie)


def save_project(p):
    path = project_path(p["movie"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(p, f, indent=1)
    os.replace(path + ".tmp", path)


def described(p):
    return [s for s in (p.get("slots") or []) if s.get("text")]


def to_srt(p):
    lines = []
    for i, s in enumerate(described(p), 1):
        lines += [str(i), "%s --> %s" % (srt_time(s["start"]), srt_time(s["end"])), s["text"], ""]
    return "\n".join(lines)


def to_vtt(p):
    out = ["WEBVTT", ""]
    for s in described(p):
        out += ["%s --> %s" % (srt_time(s["start"]).replace(",", "."), srt_time(s["end"]).replace(",", ".")),
                s["text"], ""]
    return "\n".join(out)


def to_text(p):
    out = ["Audio description for %s" % p["title"], "Made with %s %s." % (APP_NAME, VERSION), ""]
    for s in described(p):
        out.append("%s. %s" % (fmt_time(s["start"]), s["text"]))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- the describing job

class Describer:
    """Runs the whole job in a thread. progress(fraction, message) is called often."""

    def __init__(self, project, settings, progress, done, ask_cost=None):
        self.p = project
        self.s = settings
        self.progress = progress
        self.done = done
        self.ask_cost = ask_cost
        self.cancel = threading.Event()
        self.server = None
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.cancel.set()

    def _check(self):
        if self.cancel.is_set():
            raise Cancelled()

    def _run(self):
        work = tempfile.mkdtemp(prefix="smd-")
        ok, msg = False, ""
        try:
            self._job(work)
            ok = True
        except Cancelled:
            msg = "Stopped. The work so far is saved; press F5 to go on."
        except DescribeError as e:
            msg = str(e)
        except Exception as e:  # keep the app alive and tell the person
            msg = "Something went wrong: %s" % e
        finally:
            try:
                save_project(self.p)
            except OSError:
                pass
            if self.server:
                self.server.stop()
            shutil.rmtree(work, ignore_errors=True)
        self.done(ok, msg)

    def _job(self, work):
        p, s, say = self.p, self.s, self.progress
        movie = p["movie"]
        say(0.0, "Opening the movie.")
        info = probe(movie)
        if not info["video"]:
            raise DescribeError("This file has no picture, so there is nothing to describe.")
        p["duration"] = info["duration"]

        # 1. When do people talk?  (0 to 15 percent)
        if p.get("speech") is None:
            sub = sidecar_subtitles(movie)
            if sub:
                say(0.02, "Reading the subtitle file to find when people talk.")
                with open(sub, errors="replace") as f:
                    p["speech"], p["speech_source"] = parse_srt(f.read()), "subtitle file"
            elif info["subs"]:
                say(0.02, "Reading the movie's own subtitles to find when people talk.")
                rc, out, _ = run([tool("ffmpeg"), "-nostdin", "-v", "error", "-i", movie, "-map", "0:s:0",
                                  "-f", "srt", "pipe:1"], self.cancel)
                p["speech"] = parse_srt(out.decode(errors="replace")) if rc == 0 else []
                p["speech_source"] = "built-in subtitles"
            if not p.get("speech"):
                if not info["audio"]:
                    p["speech"], p["speech_source"] = [], "no sound"
                else:
                    model = whisper_model_path(s["whisper_model"])
                    if not os.path.exists(model):
                        say(0.02, "Downloading the Whisper listening model, about 140 megabytes. This happens once.")
                        download("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-%s.bin"
                                 % s["whisper_model"], model,
                                 lambda f: say(0.02 + 0.03 * f, None), self.cancel)
                    say(0.05, "Listening for dialogue with Whisper. A long movie can take a while.")
                    p["speech"] = whisper_speech(movie, model, work, self.cancel)
                    p["speech_source"] = "Whisper"
            save_project(p)
        self._check()

        # 2. Scene changes  (15 to 20 percent)
        if p.get("scenes") is None:
            say(0.15, "Finding scene changes.")
            p["scenes"] = scene_changes(movie, self.cancel)
            save_project(p)

        # 3. Plan the quiet slots
        if not p.get("slots"):
            gaps = find_gaps(p["speech"], p["duration"], float(s["min_gap"]))
            p["slots"] = plan_slots(gaps, p["scenes"], float(s["max_slot"]), s["detail"],
                                    float(s["speech_rate"]))
            save_project(p)
        slots = p["slots"]
        todo = [x for x in slots if x.get("text") is None]
        say(0.2, "Found %d quiet moments to describe, %d still to do." % (len(slots), len(todo)))

        # 4. The AI engine
        if s["engine"] == "claude":
            engine = ClaudeEngine(s["claude_model"], s.get("api_key", ""))
            if self.ask_cost and todo:
                est = estimate_cost(todo, s["claude_model"])
                if not self.ask_cost(len(todo), est):
                    raise Cancelled()
        else:
            self.server = OllamaServer()
            self.server.ensure(lambda m: say(0.2, m))
            model = s["offline_model"]
            if not self.server.has_model(model):
                say(0.2, "Downloading the offline AI model %s. This happens once and can take a long time." % model)
                self.server.pull(model, lambda f: say(0.2, "Downloading the offline AI model: %d percent." % (f * 100)),
                                 self.cancel)
            engine = OllamaEngine(self.server, model)
        p["engine"] = engine.name

        # 5. Describe each slot  (20 to 100 percent)
        previous = [x["text"] for x in slots if x.get("text")]
        base_cost = p.get("cost", 0.0)
        started = time.time()
        for n, slot in enumerate(todo):
            self._check()
            offline = s["engine"] != "claude"
            frames = slot["frames"][len(slot["frames"]) // 2:][:1] if offline else slot["frames"]
            imgs = [i for i in (frame_jpeg(movie, t, 448 if offline else 768, self.cancel)
                                for t in frames) if i]
            if not imgs:
                slot["text"] = ""
                continue
            before, after = dialogue_near(p["speech"], slot["start"], slot["end"])
            prompt = build_prompt(slot, p.get("notes", ""), previous, before, after, simple=offline)
            slot["text"] = clean_description(engine.describe(imgs, prompt), slot["words"])
            if slot["text"]:
                previous.append(slot["text"])
            p["cost"] = round(base_cost + engine.cost(), 4)
            if n % 5 == 4:
                save_project(p)
            left = (time.time() - started) / (n + 1) * (len(todo) - n - 1)
            msg = "Described %d of %d. About %s left." % (n + 1, len(todo), fmt_time(left, spoken=True))
            if slot["text"]:
                msg += " Latest, at %s: %s" % (fmt_time(slot["start"]), slot["text"])
            say(0.2 + 0.8 * (n + 1) / len(todo), msg)
        save_project(p)
        say(1.0, "Finished. %d descriptions are ready." % len(described(p)))


def estimate_cost(slots, model):
    pin, pout = CLAUDE_PRICES.get(model, (4.0, 20.0))
    images = sum(len(x["frames"]) for x in slots)
    tokens_in = images * 800 + len(slots) * 900
    tokens_out = len(slots) * 300
    return (tokens_in * pin + tokens_out * pout) / 1e6


# ---------------------------------------------------------------- speech

def piper_voice_path():
    return os.path.join(data_dir(), "voices", "en_US-lessac-medium.onnx")


def ensure_piper_voice(progress=lambda f: None, cancel=None):
    cancel = cancel or threading.Event()
    path = piper_voice_path()
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/"
    if not os.path.exists(path + ".json"):
        download(base + "en_US-lessac-medium.onnx.json", path + ".json", lambda f: None, cancel)
    if not os.path.exists(path):
        download(base + "en_US-lessac-medium.onnx", path, progress, cancel)
    return path


def tts_cache_dir():
    return os.path.join(data_dir(), "speech-cache")


def speak_to_wav(text, settings, cancel=None):
    """Render one description to a 24-bit, 48 kHz, stereo WAV. Returns (path, seconds)."""
    voice = settings.get("voice", "piper")
    rate = float(settings.get("speech_rate", 1.0))
    key = hashlib.sha1(("%s|%s|%.2f" % (voice, text, rate)).encode()).hexdigest()
    out = os.path.join(tts_cache_dir(), key + ".wav")
    if not os.path.exists(out):
        os.makedirs(tts_cache_dir(), exist_ok=True)
        raw = out + ".raw.wav"
        if voice == "piper":
            model = ensure_piper_voice(cancel=cancel)
            txt = out + ".txt"
            with open(txt, "w") as f:
                f.write(text + "\n")
            try:
                rc, _, err = run([tool("piper"), "-m", model, "--length-scale", "%.2f" % (1.0 / rate),
                                  "-i", txt, "-f", raw], cancel)
            finally:
                os.unlink(txt)
        else:
            rc, _, err = run([tool("espeak-ng"), "-s", str(int(175 * rate)), "-w", raw, text], cancel)
        if rc != 0 or not os.path.exists(raw):
            raise DescribeError("The voice could not speak: %s" % err.decode(errors="replace")[-200:])
        rc, _, err = run([tool("ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", raw, "-af",
                          "apad=pad_dur=0.15", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", out + ".tmp.wav"],
                         cancel)
        os.unlink(raw)
        if rc != 0:
            raise DescribeError("Could not prepare the voice sound.")
        os.replace(out + ".tmp.wav", out)
    with wave.open(out) as w:
        return out, w.getnframes() / float(w.getframerate())


def speak_all(p, settings, progress, cancel):
    items = described(p)
    for n, s in enumerate(items):
        if cancel.is_set():
            raise Cancelled()
        s["wav"], s["spoken"] = speak_to_wav(s["text"], settings, cancel)
        progress((n + 1) / max(1, len(items)))
    return items


# ---------------------------------------------------------------- export

SILENCE_SEC = 60


def _silence_file():
    path = os.path.join(tts_cache_dir(), "silence60.wav")
    if not os.path.exists(path):
        os.makedirs(tts_cache_dir(), exist_ok=True)
        with wave.open(path + ".tmp", "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(3)
            w.setframerate(48000)
            w.writeframes(b"\0" * (48000 * 6 * SILENCE_SEC))
        os.replace(path + ".tmp", path)
    return path


def narration_concat(items, duration):
    """Concat-list lines that lay the spoken descriptions on a silent track the length of the movie.
    A description that runs past the next one's start pushes the next one later."""
    sil = _silence_file()
    lines = ["ffconcat version 1.0"]
    pos = 0.0

    def gap(sec):
        while sec > 0.0005:
            piece = min(sec, SILENCE_SEC)
            lines.extend(["file '%s'" % sil.replace("'", "'\\''"), "outpoint %.4f" % piece])
            sec -= piece

    for s in items:
        start = max(s["start"] + 0.1, pos)
        gap(start - pos)
        lines.append("file '%s'" % s["wav"].replace("'", "'\\''"))
        pos = start + s["spoken"]
    gap(max(0.0, duration - pos))
    return "\n".join(lines) + "\n"


def export_movie(p, settings, out_path, progress, cancel):
    """Make a copy of the movie with a described sound track (first) and the original (second)."""
    say = progress
    say(0.0, "Making the spoken descriptions.")
    items = speak_all(p, settings, lambda f: say(0.4 * f, "Making the spoken descriptions: %d percent." % (f * 100)),
                      cancel)
    if not items:
        raise DescribeError("There are no descriptions yet.")
    work = tempfile.mkdtemp(prefix="smd-export-")
    try:
        concat = os.path.join(work, "narration.ffconcat")
        with open(concat, "w") as f:
            f.write(narration_concat(items, p["duration"]))
        srt = os.path.join(work, "descriptions.srt")
        with open(srt, "w") as f:
            f.write(to_srt(p))
        info = probe(p["movie"])
        duck = float(settings.get("duck", 0.3))
        mp4 = settings.get("export_format") == "mp4" or out_path.lower().endswith(".mp4")
        if info["audio"]:
            graph = ("[1:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[n1][n2];"
                     "[0:a:0]aformat=sample_rates=48000:channel_layouts=stereo[m];"
                     "[m][n1]sidechaincompress=threshold=0.01:ratio=%.1f:attack=30:release=500:makeup=1[d];"
                     "[d][n2]amix=inputs=2:normalize=0:duration=first[out]" % (1.0 / max(0.05, duck) * 2))
        else:
            graph = "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[out]"
        cmd = [tool("ffmpeg"), "-nostdin", "-v", "error", "-progress", "pipe:2", "-y",
               "-i", p["movie"], "-f", "concat", "-safe", "0", "-i", concat, "-i", srt,
               "-filter_complex", graph, "-map", "0:v:0", "-map", "[out]"]
        if info["audio"]:
            cmd += ["-map", "0:a:0"]
        cmd += ["-map", "2:0", "-c:v", "copy"]
        if mp4:
            cmd += ["-c:a:0", "aac", "-b:a:0", "256k", "-c:s", "mov_text"]
            if info["audio"]:
                cmd += ["-c:a:1", "aac", "-b:a:1", "192k"]
        else:
            cmd += ["-c:a:0", "flac", "-sample_fmt:a:0", "s32", "-bits_per_raw_sample:a:0", "24", "-c:s", "srt"]
            if info["audio"]:
                cmd += ["-c:a:1", "copy"]
        cmd += ["-ar:a:0", "48000", "-ac:a:0", "2",
                "-metadata:s:a:0", "title=With audio description", "-metadata:s:a:0", "language=eng",
                "-disposition:a:0", "default"]
        if info["audio"]:
            cmd += ["-metadata:s:a:1", "title=Original sound", "-disposition:a:1", "0"]
        cmd += ["-metadata:s:s:0", "title=Audio description text", "-disposition:s:0", "0",
                "-t", "%.3f" % p["duration"], out_path]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        tail = []
        for line in proc.stderr:
            if cancel.is_set():
                proc.kill()
                proc.wait()
                if os.path.exists(out_path):
                    os.unlink(out_path)
                raise Cancelled()
            line = line.decode(errors="replace").strip()
            m = re.match(r"out_time_us=(\d+)", line)
            if m and p["duration"]:
                f = min(1.0, int(m.group(1)) / 1e6 / p["duration"])
                say(0.4 + 0.6 * f, "Mixing the new movie: %d percent." % (f * 100))
            elif "=" not in line:
                tail.append(line)
        if proc.wait() != 0:
            if os.path.exists(out_path):
                os.unlink(out_path)
            raise DescribeError("Mixing failed: %s" % " ".join(tail[-3:])[:300])
        say(1.0, "The described movie is saved.")
    finally:
        shutil.rmtree(work, ignore_errors=True)
