#!/usr/bin/env python3
# Sona Audio Description Creator - accessible audio description maker.
# Copyright (C) 2026 Carol and Josh (jhdrummer3)
# License: GNU AGPL version 3 or later. See LICENSE.

import os
import sys
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GLib, Gst, Gtk  # noqa: E402

import describer_core as core  # noqa: E402

KEYS_HELP = """Keys in Sona Audio Description Creator

Control O: open a movie.
F5: describe the movie (or go on where it stopped).
Control Period: stop describing, playing or saving.
Control P: play the movie with descriptions, or pause it.
Control Left and Control Right: go back or forward 10 seconds.
Control Shift Left and Control Shift Right: go to the previous or next description.
Control R: say the last description again.
Control T: tell the time in the movie.
Control E: save a copy of the movie with the descriptions mixed in.
Control S: save the descriptions as text and subtitles.
Control Comma: settings.
In the list of descriptions: Enter plays from there, F2 edits, Delete removes,
Control D asks the AI to describe that moment again.
F1: this help.  Control Q: quit.
"""


def idle(fn, *a):
    GLib.idle_add(lambda: (fn(*a), False)[1])


class SettingsDialog(Gtk.Dialog):
    def __init__(self, parent, s):
        super().__init__(title="Settings", transient_for=parent, modal=True)
        self.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Save", Gtk.ResponseType.OK)
        self.set_default_response(Gtk.ResponseType.OK)
        self.s = dict(s)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=12)
        self.get_content_area().add(grid)
        self.row = 0

        def add(label, widget):
            l = Gtk.Label(label=label, use_underline=True, xalign=0)
            l.set_mnemonic_widget(widget)
            grid.attach(l, 0, self.row, 1, 1)
            grid.attach(widget, 1, self.row, 1, 1)
            self.row += 1
            return widget

        def combo(items, value):
            c = Gtk.ComboBoxText()
            for k, v in items:
                c.append(k, v)
            c.set_active_id(value)
            if c.get_active_id() is None:
                c.set_active(0)
            return c

        def spin(value, lo, hi, step, digits):
            sp = Gtk.SpinButton.new_with_range(lo, hi, step)
            sp.set_digits(digits)
            sp.set_value(float(value))
            return sp

        self.engine = add("Who _describes the pictures", combo(
            [("claude", "Claude, online (best, costs a little)"),
             ("offline", "Offline AI on this computer (free, private, slower)")], s["engine"]))
        self.claude_model = add("_Claude model", combo(core.CLAUDE_MODELS, s["claude_model"]))
        self.key = Gtk.Entry(visibility=False, text=s.get("api_key", ""), width_chars=40)
        self.key.set_placeholder_text("Leave empty to use ANTHROPIC_API_KEY")
        add("Anthropic API _key", self.key)
        self.offline_model = add("_Offline model", combo(core.OFFLINE_MODELS, s["offline_model"]))
        self.detail = add("Description _length", combo(
            [("short", "Short"), ("medium", "Medium"), ("detailed", "Detailed")], s["detail"]))
        self.voice = add("_Voice", combo(
            [("piper", "Piper, natural voice (downloads 60 MB once)"), ("espeak", "eSpeak, robot voice")],
            s["voice"]))
        self.rate = add("Speech _speed (1 is normal)", spin(s["speech_rate"], 0.6, 2.0, 0.1, 1))
        self.duck = add("Movie volume while describing, _percent", spin(float(s["duck"]) * 100, 0, 100, 5, 0))
        self.gap = add("Shortest _quiet gap to describe, seconds", spin(s["min_gap"], 1.0, 10.0, 0.5, 1))
        self.extended = Gtk.CheckButton(label="_Pause the movie when a description needs more time",
                                        use_underline=True, active=bool(s["extended"]))
        grid.attach(self.extended, 0, self.row, 2, 1)
        self.row += 1
        self.fmt = add("Saved movie _type", combo(
            [("mkv", "MKV with studio sound (24-bit, 48 kHz)"), ("mp4", "MP4 for phones and TVs")],
            s["export_format"]))
        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=60, label=(
            "Length, quiet gap and speed apply to movies you describe from now on. "
            "To use them on a movie already described, choose Describe again from the start."))
        grid.attach(note, 0, self.row, 2, 1)
        self.show_all()

    def values(self):
        s = self.s
        s["engine"] = self.engine.get_active_id()
        s["claude_model"] = self.claude_model.get_active_id()
        s["api_key"] = self.key.get_text().strip()
        s["offline_model"] = self.offline_model.get_active_id()
        s["detail"] = self.detail.get_active_id()
        s["voice"] = self.voice.get_active_id()
        s["speech_rate"] = round(self.rate.get_value(), 2)
        s["duck"] = round(self.duck.get_value() / 100.0, 2)
        s["min_gap"] = round(self.gap.get_value(), 2)
        s["extended"] = self.extended.get_active()
        s["export_format"] = self.fmt.get_active_id()
        return s


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=core.APP_NAME)
        self.set_default_size(900, 640)
        self.settings = core.load_settings()
        self.project = None
        self.job = None          # running Describer
        self.cancel = None       # for export and speech jobs
        self.last_said = ""
        self.last_tenth = -1
        self.movie_pl = None
        self.narr_pl = None
        self.next_idx = 0
        self.items = []
        self.paused_for_narration = False
        self.narrating = None

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(box)
        box.pack_start(self._menu(), False, False, 0)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)
        box.pack_start(inner, True, True, 0)
        self.movie_label = Gtk.Label(xalign=0, wrap=True, selectable=True,
                                     label="No movie is open. Press Control O to open one.")
        inner.pack_start(self.movie_label, False, False, 0)

        nb = Gtk.Box(spacing=8)
        nl = Gtk.Label(label="_Notes for the describer (names of characters, and so on):", use_underline=True)
        self.notes = Gtk.Entry(hexpand=True)
        self.notes.set_placeholder_text("Example: Anna is the girl with red hair. Tom is her brother.")
        nl.set_mnemonic_widget(self.notes)
        nb.pack_start(nl, False, False, 0)
        nb.pack_start(self.notes, True, True, 0)
        inner.pack_start(nb, False, False, 0)

        bb = Gtk.Box(spacing=6)
        self.b_open = Gtk.Button.new_with_mnemonic("_Open movie")
        self.b_desc = Gtk.Button.new_with_mnemonic("_Describe")
        self.b_play = Gtk.Button.new_with_mnemonic("_Play with descriptions")
        self.b_export = Gtk.Button.new_with_mnemonic("Save described _movie")
        self.b_stop = Gtk.Button.new_with_mnemonic("S_top")
        for b, fn in ((self.b_open, self.open_movie), (self.b_desc, self.describe),
                      (self.b_play, self.play_pause), (self.b_export, self.export),
                      (self.b_stop, self.stop)):
            b.connect("clicked", lambda _b, f=fn: f())
            bb.pack_start(b, False, False, 0)
        inner.pack_start(bb, False, False, 0)

        self.bar = Gtk.ProgressBar(show_text=True, text="Ready")
        self.bar.get_accessible().set_name("Progress")
        inner.pack_start(self.bar, False, False, 0)
        self.status = Gtk.Label(xalign=0, wrap=True, selectable=True, label="Ready.")
        self.status.get_accessible().set_name("Status")
        inner.pack_start(self.status, False, False, 0)

        self.video_box = Gtk.Box()
        self.video_box.set_size_request(-1, 0)
        inner.pack_start(self.video_box, False, False, 0)

        lbl = Gtk.Label(label="Desc_riptions:", use_underline=True, xalign=0)
        inner.pack_start(lbl, False, False, 0)
        self.store = Gtk.ListStore(str, str, int)
        self.tree = Gtk.TreeView(model=self.store, headers_visible=True)
        lbl.set_mnemonic_widget(self.tree)
        self.tree.get_accessible().set_name("Descriptions")
        for i, title in enumerate(("Time", "Description")):
            r = Gtk.CellRendererText()
            if i == 1:
                r.set_property("wrap-mode", 2)
                r.set_property("wrap-width", 650)
            self.tree.append_column(Gtk.TreeViewColumn(title, r, text=i))
        self.tree.set_search_column(1)
        self.tree.connect("row-activated", lambda *_: self.play_from_selected())
        self.tree.connect("key-press-event", self._tree_key)
        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.add(self.tree)
        inner.pack_start(sw, True, True, 0)

        self.connect("delete-event", self._on_close)
        self._update_buttons()

    # ------------------------------------------------------------ menus
    def _menu(self):
        bar = Gtk.MenuBar()
        acc = Gtk.AccelGroup()
        self.add_accel_group(acc)

        def menu(title, entries):
            top = Gtk.MenuItem.new_with_mnemonic(title)
            m = Gtk.Menu()
            m.set_accel_group(acc)
            top.set_submenu(m)
            for e in entries:
                if e is None:
                    m.append(Gtk.SeparatorMenuItem())
                    continue
                label, key, fn = e
                it = Gtk.MenuItem.new_with_mnemonic(label)
                it.connect("activate", lambda _i, f=fn: f())
                if key:
                    k, mod = Gtk.accelerator_parse(key)
                    it.add_accelerator("activate", acc, k, mod, Gtk.AccelFlags.VISIBLE)
                m.append(it)
            bar.append(top)

        menu("_File", [("_Open movie…", "<Control>o", self.open_movie),
                       ("Save described _movie…", "<Control>e", self.export),
                       ("_Save descriptions as text and subtitles…", "<Control>s", self.save_text),
                       None, ("_Quit", "<Control>q", self.quit)])
        menu("_Describe", [("_Describe the movie", "F5", self.describe),
                           ("Describe again from the _start", None, self.describe_again),
                           ("Describe the _chosen moment again", "<Control>d", self.redescribe_selected),
                           ("_Edit the chosen description", "F2", self.edit_selected),
                           ("S_top", "<Control>period", self.stop)])
        menu("_Play", [("_Play or pause", "<Control>p", self.play_pause),
                       ("_Back 10 seconds", "<Control>Left", lambda: self.seek_by(-10)),
                       ("_Forward 10 seconds", "<Control>Right", lambda: self.seek_by(10)),
                       ("Pre_vious description", "<Control><Shift>Left", lambda: self.jump_desc(-1)),
                       ("_Next description", "<Control><Shift>Right", lambda: self.jump_desc(1)),
                       ("_Repeat the last description", "<Control>r", self.repeat),
                       ("Tell the _time", "<Control>t", self.tell_time)])
        menu("_Settings", [("_Settings…", "<Control>comma", self.open_settings)])
        menu("_Help", [("_Keys", "F1", lambda: self.message("Keys", KEYS_HELP)),
                       ("_About", None, self.about)])
        return bar

    # ------------------------------------------------------------ helpers
    def message(self, title, text, kind=Gtk.MessageType.INFO):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=kind,
                              buttons=Gtk.ButtonsType.OK, text=title, title=title)
        d.format_secondary_text(text)
        d.run()
        d.destroy()

    def ask(self, title, text, yes="_Yes", no="_No"):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION, text=title,
                              title=title)
        d.format_secondary_text(text)
        d.add_buttons(no, Gtk.ResponseType.NO, yes, Gtk.ResponseType.YES)
        d.set_default_response(Gtk.ResponseType.YES)
        r = d.run()
        d.destroy()
        return r == Gtk.ResponseType.YES

    def set_progress(self, frac, msg):
        if frac is not None:
            self.bar.set_fraction(max(0.0, min(1.0, frac)))
            tenth = int(frac * 10 + 1e-6)
            self.bar.set_text("%d percent" % (frac * 100))
            if tenth != self.last_tenth:
                self.last_tenth = tenth
                self.bar.get_accessible().set_description("%d percent done" % (tenth * 10))
        if msg:
            self.status.set_text(msg)

    def busy(self):
        return self.job is not None or self.cancel is not None

    def _update_buttons(self):
        has = self.project is not None
        ready = has and bool(core.described(self.project))
        self.b_desc.set_sensitive(has and not self.busy())
        self.b_play.set_sensitive(ready and not self.busy())
        self.b_export.set_sensitive(ready and not self.busy())
        self.b_stop.set_sensitive(self.busy() or self.movie_pl is not None)
        self.notes.set_sensitive(has and self.job is None)

    def refresh_list(self, select_start=None):
        self.store.clear()
        if not self.project:
            return
        sel = None
        for i, s in enumerate(self.project.get("slots") or []):
            if s.get("text"):
                it = self.store.append([core.fmt_time(s["start"]), s["text"], i])
                if select_start is not None and abs(s["start"] - select_start) < 0.01:
                    sel = it
        if sel:
            self.tree.get_selection().select_iter(sel)

    def selected_slot(self):
        model, it = self.tree.get_selection().get_selected()
        if not it:
            return None
        return model[it][2]

    def _save_notes(self):
        if self.project is not None:
            self.project["notes"] = self.notes.get_text()
            core.save_project(self.project)

    # ------------------------------------------------------------ open
    def open_movie(self):
        if self.busy():
            return self.message("Please wait", "Stop the current job first with Control Period.")
        d = Gtk.FileChooserDialog(title="Open a movie", transient_for=self, action=Gtk.FileChooserAction.OPEN)
        d.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Open", Gtk.ResponseType.ACCEPT)
        f = Gtk.FileFilter()
        f.set_name("Movies")
        for pat in ("*.mp4", "*.mkv", "*.avi", "*.mov", "*.webm", "*.m4v", "*.mpg", "*.mpeg", "*.wmv", "*.ts",
                    "*.MP4", "*.MKV", "*.AVI", "*.MOV"):
            f.add_pattern(pat)
        d.add_filter(f)
        allf = Gtk.FileFilter()
        allf.set_name("All files")
        allf.add_pattern("*")
        d.add_filter(allf)
        videos = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS)
        if videos and os.path.isdir(videos):
            d.set_current_folder(videos)
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        if path:
            self.load(path)

    def load(self, path):
        self.stop_player()
        self.project = core.load_project(path)
        self.notes.set_text(self.project.get("notes", ""))
        n = len(core.described(self.project))
        total = len(self.project.get("slots") or [])
        text = "Movie: %s." % self.project["title"]
        if n:
            todo = len([s for s in self.project["slots"] if s.get("text") is None])
            text += " %d descriptions are saved." % n
            if todo:
                text += " %d moments are not described yet; press F5 to go on." % todo
        elif total:
            text += " Describing was started; press F5 to go on."
        else:
            text += " Type any character names in the notes, then press F5 to describe it."
        self.movie_label.set_text(text)
        self.set_title("%s - %s" % (self.project["title"], core.APP_NAME))
        self.refresh_list()
        self.set_progress(0, text)
        self._update_buttons()

    # ------------------------------------------------------------ describe
    def describe(self):
        if not self.project or self.busy():
            return
        self.stop_player()
        self._save_notes()
        s = self.settings
        if s["engine"] == "claude" and not (s.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
                                             or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            self.message("An API key is needed",
                         "To use Claude, put your Anthropic API key in Settings (Control Comma). "
                         "You can get one at console.anthropic.com. Or choose the offline AI in Settings.")
            return
        self.last_tenth = -1
        self.job = core.Describer(self.project, s,
                                  lambda f, m: idle(self._job_progress, f, m),
                                  lambda ok, msg: idle(self._job_done, ok, msg),
                                  ask_cost=self._ask_cost_from_thread)
        self.job.start()
        self._update_buttons()

    def _ask_cost_from_thread(self, count, dollars):
        answer = {}
        ev = threading.Event()

        def show():
            answer["ok"] = self.ask(
                "Describe with Claude?",
                "There are %d moments to describe. With %s this should cost about $%.2f, "
                "maybe more or less. Go ahead?" % (count, self.settings["claude_model"], dollars),
                yes="_Describe", no="_Cancel")
            ev.set()
        idle(show)
        ev.wait()
        return answer["ok"]

    def _job_progress(self, frac, msg):
        self.set_progress(frac, msg)
        if frac is not None and self.project and self.project.get("slots"):
            # Add new descriptions to the list as they arrive.
            if len(self.store) != len(core.described(self.project)):
                self.refresh_list()

    def _job_done(self, ok, msg):
        self.job = None
        self.refresh_list()
        self._update_buttons()
        n = len(core.described(self.project)) if self.project else 0
        if ok:
            cost = self.project.get("cost", 0)
            extra = (" Claude cost about $%.2f in all." % cost) if cost else ""
            self.set_progress(1.0, "Finished. %d descriptions are ready.%s" % (n, extra))
            self.message("Describing finished",
                         "%d descriptions are ready.%s Press Control P to play the movie with them, "
                         "or Control E to save a described copy." % (n, extra))
        else:
            self.set_progress(None, msg)
            self.message("Describing stopped", msg, Gtk.MessageType.WARNING)

    def describe_again(self):
        if not self.project or self.busy():
            return
        if not self.ask("Describe again from the start?",
                        "All descriptions of this movie will be thrown away and made again."):
            return
        self.project["slots"] = None
        core.save_project(self.project)
        self.refresh_list()
        self.describe()

    def redescribe_selected(self):
        i = self.selected_slot()
        if i is None or self.busy():
            return
        slot = self.project["slots"][i]
        s = self.settings
        self.cancel = threading.Event()
        self._update_buttons()
        self.set_progress(None, "Describing the moment at %s again." % core.fmt_time(slot["start"]))

        def work():
            server = None
            try:
                if s["engine"] == "claude":
                    engine = core.ClaudeEngine(s["claude_model"], s.get("api_key", ""))
                else:
                    server = core.OllamaServer()
                    server.ensure()
                    if not server.has_model(s["offline_model"]):
                        raise core.DescribeError("Describe the movie first, so the offline model is downloaded.")
                    engine = core.OllamaEngine(server, s["offline_model"])
                p = self.project
                offline = s["engine"] != "claude"
                frames = slot["frames"][len(slot["frames"]) // 2:][:1] if offline else slot["frames"]
                imgs = [x for x in (core.frame_jpeg(p["movie"], t, 448 if offline else 768) for t in frames) if x]
                prev = [x["text"] for x in p["slots"] if x.get("text") and x is not slot]
                before, after = core.dialogue_near(p["speech"], slot["start"], slot["end"])
                prompt = core.build_prompt(slot, p.get("notes", ""), prev, before, after, simple=offline)
                prompt += "\nThe viewer asked for a new description of this moment. Do not answer SKIP."
                text = core.clean_description(engine.describe(imgs, prompt), slot["words"])
                p["cost"] = round(p.get("cost", 0) + engine.cost(), 4)
                idle(self._redescribed, slot, text, "")
            except Exception as e:
                idle(self._redescribed, slot, None, str(e))
            finally:
                if server:
                    server.stop()
        threading.Thread(target=work, daemon=True).start()

    def _redescribed(self, slot, text, err):
        self.cancel = None
        if err:
            self.message("Could not describe again", err, Gtk.MessageType.WARNING)
        elif text:
            slot["text"] = text
            core.save_project(self.project)
            self.set_progress(None, "New description at %s: %s" % (core.fmt_time(slot["start"]), text))
        else:
            self.set_progress(None, "The AI found nothing new to say there.")
        self.refresh_list(select_start=slot["start"])
        self._update_buttons()

    def edit_selected(self):
        i = self.selected_slot()
        if i is None:
            return
        slot = self.project["slots"][i]
        d = Gtk.Dialog(title="Edit description at %s" % core.fmt_time(slot["start"]),
                       transient_for=self, modal=True)
        d.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Save", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        e = Gtk.Entry(text=slot["text"], width_chars=70, activates_default=True)
        l = Gtk.Label(label="_Description:", use_underline=True, xalign=0)
        l.set_mnemonic_widget(e)
        box = d.get_content_area()
        box.set_spacing(6)
        box.set_border_width(10)
        box.add(l)
        box.add(e)
        d.show_all()
        if d.run() == Gtk.ResponseType.OK and e.get_text().strip():
            slot["text"] = e.get_text().strip()
            core.save_project(self.project)
            self.refresh_list(select_start=slot["start"])
        d.destroy()

    def _tree_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Delete:
            i = self.selected_slot()
            if i is not None and self.ask("Remove this description?", self.project["slots"][i]["text"]):
                self.project["slots"][i]["text"] = ""
                core.save_project(self.project)
                self.refresh_list()
            return True
        return False

    # ------------------------------------------------------------ text export
    def save_text(self):
        if not self.project or not core.described(self.project):
            return self.message("Nothing to save yet", "Describe the movie first with F5.")
        d = Gtk.FileChooserDialog(title="Save the descriptions", transient_for=self,
                                  action=Gtk.FileChooserAction.SAVE, do_overwrite_confirmation=True)
        d.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Save", Gtk.ResponseType.ACCEPT)
        d.set_current_name(self.project["title"] + " - audio description.txt")
        d.set_current_folder(os.path.dirname(self.project["movie"]) if os.access(
            os.path.dirname(self.project["movie"]), os.W_OK) else os.path.expanduser("~"))
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        if not path:
            return
        base = os.path.splitext(path)[0]
        try:
            with open(base + ".txt", "w") as f:
                f.write(core.to_text(self.project))
            with open(base + ".srt", "w") as f:
                f.write(core.to_srt(self.project))
            with open(base + ".vtt", "w") as f:
                f.write(core.to_vtt(self.project))
        except OSError as e:
            return self.message("Could not save", str(e), Gtk.MessageType.ERROR)
        self.message("Saved", "Saved three files next to each other: a text file to read, "
                     "and SRT and VTT subtitle files.\n%s.txt" % base)

    # ------------------------------------------------------------ movie export
    def export(self):
        if not self.project or not core.described(self.project) or self.busy():
            return
        self.stop_player()
        ext = ".mp4" if self.settings["export_format"] == "mp4" else ".mkv"
        d = Gtk.FileChooserDialog(title="Save the described movie", transient_for=self,
                                  action=Gtk.FileChooserAction.SAVE, do_overwrite_confirmation=True)
        d.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Save", Gtk.ResponseType.ACCEPT)
        d.set_current_name(self.project["title"] + " (described)" + ext)
        videos = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS) or os.path.expanduser("~")
        if os.path.isdir(videos):
            d.set_current_folder(videos)
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        if not path:
            return
        if os.path.abspath(path) == os.path.abspath(self.project["movie"]):
            return self.message("Choose another name", "The described movie cannot replace the original.")
        self.cancel = threading.Event()
        self.last_tenth = -1
        self._update_buttons()

        def work():
            try:
                core.export_movie(self.project, self.settings, path,
                                  lambda f, m: idle(self.set_progress, f, m), self.cancel)
                idle(self._export_done, path, "")
            except core.Cancelled:
                idle(self._export_done, None, "Saving was stopped.")
            except Exception as e:
                idle(self._export_done, None, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _export_done(self, path, err):
        self.cancel = None
        self._update_buttons()
        if path:
            self.message("The described movie is saved",
                         "%s\n\nIts first sound track has the descriptions. The second one is the original "
                         "sound, and the descriptions are also inside as subtitles." % path)
        else:
            self.set_progress(None, err)
            self.message("The movie was not saved", err, Gtk.MessageType.WARNING)

    # ------------------------------------------------------------ player
    def play_from_selected(self):
        i = self.selected_slot()
        if i is None:
            return
        self.play_pause(start_at=max(0.0, self.project["slots"][i]["start"] - 0.5))

    def play_pause(self, start_at=None):
        if not self.project or not core.described(self.project):
            return
        if self.movie_pl is not None and start_at is None:
            _, state, _ = self.movie_pl.get_state(0)
            if self.paused_for_narration:
                return
            if state == Gst.State.PLAYING:
                self.movie_pl.set_state(Gst.State.PAUSED)
                if self.narr_pl:
                    self.narr_pl.set_state(Gst.State.PAUSED)
                self.set_progress(None, "Paused at %s." % core.fmt_time(self.position()))
            else:
                self.movie_pl.set_state(Gst.State.PLAYING)
                if self.narrating and self.narr_pl:
                    self.narr_pl.set_state(Gst.State.PLAYING)
                self.set_progress(None, "Playing.")
            return
        if self.busy():
            return
        if self.movie_pl is not None:
            self.seek_to(start_at)
            return
        # First play: make sure all descriptions have a voice (cached after the first time).
        self.cancel = threading.Event()
        self._update_buttons()
        self.set_progress(0, "Getting the voice ready.")

        def work():
            try:
                items = core.speak_all(self.project, self.settings,
                                       lambda f: idle(self.set_progress, f, "Getting the voice ready: %d percent."
                                                      % (f * 100)), self.cancel)
                idle(self._start_player, items, start_at or 0.0, "")
            except core.Cancelled:
                idle(self._start_player, None, 0, "Stopped.")
            except Exception as e:
                idle(self._start_player, None, 0, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _start_player(self, items, start_at, err):
        self.cancel = None
        if err or not items:
            self._update_buttons()
            if err and err != "Stopped.":
                self.message("Cannot play", err, Gtk.MessageType.WARNING)
            return
        self.items = items
        self.movie_pl = Gst.ElementFactory.make("playbin", "movie")
        self.movie_pl.set_property("uri", Gst.filename_to_uri(self.project["movie"]))
        sink = Gst.ElementFactory.make("gtksink", None)
        if sink is not None:
            self.movie_pl.set_property("video-sink", sink)
            w = sink.get_property("widget")
            w.set_size_request(-1, 260)
            self.video_box.pack_start(w, True, True, 0)
            w.show()
        else:
            self.movie_pl.set_property("video-sink", Gst.ElementFactory.make("fakesink", None))
        self.narr_pl = Gst.ElementFactory.make("playbin", "narration")
        self.narr_pl.set_property("video-sink", Gst.ElementFactory.make("fakesink", None))
        for pl, fn in ((self.movie_pl, self._movie_msg), (self.narr_pl, self._narr_msg)):
            bus = pl.get_bus()
            bus.add_signal_watch()
            bus.connect("message", fn)
        self.movie_pl.set_state(Gst.State.PAUSED)
        self.movie_pl.get_state(5 * Gst.SECOND)
        self.seek_to(start_at)
        self.movie_pl.set_state(Gst.State.PLAYING)
        self.timer = GLib.timeout_add(100, self._tick)
        self.set_progress(None, "Playing with descriptions. Control P pauses, Control Period stops.")
        self._update_buttons()

    def position(self):
        if not self.movie_pl:
            return 0.0
        ok, pos = self.movie_pl.query_position(Gst.Format.TIME)
        return pos / Gst.SECOND if ok else 0.0

    def seek_to(self, t):
        if not self.movie_pl:
            return
        t = max(0.0, min(t, self.project["duration"] or t))
        self._end_narration()
        self.movie_pl.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                  int(t * Gst.SECOND))
        self.next_idx = next((i for i, s in enumerate(self.items) if s["start"] >= t - 0.05), len(self.items))
        self.set_progress(None, "At %s." % core.fmt_time(t))

    def seek_by(self, sec):
        if self.movie_pl:
            self.seek_to(self.position() + sec)

    def jump_desc(self, step):
        if not self.movie_pl:
            return
        pos = self.position()
        if step > 0:
            i = next((i for i, s in enumerate(self.items) if s["start"] > pos + 0.5), None)
        else:
            before = [i for i, s in enumerate(self.items) if s["start"] < pos - 2.0]
            i = before[-1] if before else None
        if i is None:
            self.set_progress(None, "No more descriptions that way.")
            return
        self.seek_to(max(0.0, self.items[i]["start"] - 0.3))

    def _tick(self):
        if not self.movie_pl:
            return False
        pos = self.position()
        if self.narrating is None and self.next_idx < len(self.items):
            s = self.items[self.next_idx]
            if pos >= s["start"]:
                self.next_idx += 1
                if pos - s["start"] < 1.5:
                    self._narrate(s)
        elif self.narrating is not None and self.settings["extended"] and not self.paused_for_narration:
            s = self.narrating
            nxt = self.items[self.next_idx]["start"] if self.next_idx < len(self.items) else 1e12
            if pos >= min(s["end"], nxt) - 0.1:
                # The description needs more time than the quiet gap: hold the movie.
                self.paused_for_narration = True
                self.movie_pl.set_state(Gst.State.PAUSED)
        return True

    def _narrate(self, s):
        self.narrating = s
        self.last_said = s["text"]
        self.movie_pl.set_property("volume", float(self.settings["duck"]))
        self.narr_pl.set_state(Gst.State.NULL)
        self.narr_pl.set_property("uri", Gst.filename_to_uri(s["wav"]))
        self.narr_pl.set_state(Gst.State.PLAYING)
        self.status.set_text("%s: %s" % (core.fmt_time(s["start"]), s["text"]))

    def _end_narration(self):
        if self.narr_pl:
            self.narr_pl.set_state(Gst.State.NULL)
        self.narrating = None
        if self.movie_pl:
            self.movie_pl.set_property("volume", 1.0)
            if self.paused_for_narration:
                self.paused_for_narration = False
                self.movie_pl.set_state(Gst.State.PLAYING)

    def _narr_msg(self, _bus, msg):
        if msg.type in (Gst.MessageType.EOS, Gst.MessageType.ERROR):
            self._end_narration()

    def _movie_msg(self, _bus, msg):
        if msg.type == Gst.MessageType.EOS:
            self.stop_player()
            self.set_progress(None, "The movie has ended.")
        elif msg.type == Gst.MessageType.ERROR:
            err, _ = msg.parse_error()
            self.stop_player()
            self.message("The movie cannot play", err.message, Gtk.MessageType.WARNING)

    def stop_player(self):
        if self.movie_pl is None:
            return
        for pl in (self.narr_pl, self.movie_pl):
            if pl:
                pl.set_state(Gst.State.NULL)
                pl.get_bus().remove_signal_watch()
        self.movie_pl = self.narr_pl = None
        self.narrating = None
        self.paused_for_narration = False
        for c in self.video_box.get_children():
            self.video_box.remove(c)
        self._update_buttons()

    def repeat(self):
        if self.last_said and self.narr_pl and self.narrating is None:
            s = next((x for x in self.items if x["text"] == self.last_said), None)
            if s:
                self._narrate(s)
        elif self.last_said:
            self.set_progress(None, self.last_said)

    def tell_time(self):
        if self.movie_pl:
            self.set_progress(None, "%s of %s." % (core.fmt_time(self.position(), True),
                                                    core.fmt_time(self.project["duration"], True)))
        else:
            self.set_progress(None, "The movie is not playing.")

    # ------------------------------------------------------------ the rest
    def stop(self):
        if self.job:
            self.job.stop()
            self.set_progress(None, "Stopping. Please wait.")
        elif self.cancel:
            self.cancel.set()
            self.set_progress(None, "Stopping. Please wait.")
        elif self.movie_pl:
            self.stop_player()
            self.set_progress(None, "Stopped playing.")

    def open_settings(self):
        d = SettingsDialog(self, self.settings)
        if d.run() == Gtk.ResponseType.OK:
            self.settings = d.values()
            core.save_settings(self.settings)
            self.set_progress(None, "Settings saved.")
        d.destroy()

    def about(self):
        d = Gtk.AboutDialog(transient_for=self, modal=True, program_name=core.APP_NAME, version=core.VERSION,
                            comments="Makes audio description for movies, so blind and low-vision people "
                                     "can follow what happens on screen.",
                            copyright=core.COPYRIGHT, license_type=Gtk.License.AGPL_3_0,
                            website="https://github.com/sona-groop/sona-audio-description-creator")
        d.run()
        d.destroy()

    def _on_close(self, *_):
        self.quit()
        return True

    def quit(self):
        if self.job:
            self.job.stop()
            self.job.thread.join(15)
        if self.cancel:
            self.cancel.set()
        self._save_notes()
        self.stop_player()
        self.get_application().quit()


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.sona.AudioDescriptionCreator")
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = Window(self)
        self.win.show_all()
        self.win.present()
        if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
            self.win.load(sys.argv[1])


def main():
    Gst.init(None)
    GLib.set_prgname(core.APP_ID)
    app = App()
    return app.run(sys.argv[:1])


if __name__ == "__main__":
    sys.exit(main())
