# Sona Audio Description Creator

Sona Audio Description Creator makes audio description for movies. Blind and low-vision people can then hear what happens on screen.

The app works with the Linda and Orca screen readers. You can do everything with the keyboard.

## How it works

1. Open a movie file (Control O).
2. Type any character names in the notes box, for example "Anna is the girl with red hair". The describer then uses the names.
3. Press F5. The app:
   - finds when people talk. It reads a subtitle file next to the movie, or the movie's own subtitles. If there are none, it listens with Whisper.
   - finds the quiet gaps between lines of dialogue, and the scene changes.
   - takes a few pictures in each gap and asks an AI to describe them.
4. When it is done, you can:
   - play the movie with descriptions (Control P). The movie gets quieter while a description is spoken. If a description needs more time, the movie waits.
   - save a copy of the movie with the descriptions mixed in (Control E). It can be played in VLC or on a phone.
   - save the descriptions as a text file to read, plus SRT and VTT subtitle files (Control S).

You can edit any description (F2), remove it (Delete) or ask the AI to describe that moment again (Control D).

Work is saved as it goes. If you stop, or the computer turns off, press F5 again to go on where it stopped.

## Who describes the pictures

Choose this in Settings (Control Comma).

- Claude, online. This gives the best descriptions. You need an Anthropic API key from console.anthropic.com. Before it starts, the app tells you about how much the movie will cost and asks first. A two-hour movie with Claude Opus 5.5 might cost about 5 to 15 dollars. Claude Sonnet 5.5 costs about half as much, and Claude Haiku 5.5 much less.
- Offline AI on this computer. This is free and private, and uses Ollama. The model downloads once, 2 to 6 GB. Without a graphics card it is slow, so a long movie can take many hours. The descriptions are simpler.

## Voices

- Piper is a natural voice. It downloads once, about 60 MB.
- eSpeak is the robot voice.

All description sound is made as 24-bit, 48,000 Hz stereo. The MKV copy keeps that quality as FLAC sound. The MP4 copy uses AAC sound so phones and TVs can play it.

## Keys

- Control O: open a movie
- F5: describe, or go on where it stopped
- Control Period: stop
- Control P: play or pause with descriptions
- Control Left and Control Right: back or forward 10 seconds
- Control Shift Left and Control Shift Right: previous or next description
- Control R: repeat the last description
- Control T: tell the time in the movie
- Control E: save the described movie
- Control S: save the descriptions as text and subtitles
- Control Comma: settings
- F1: keys help

## Windows

SonaAudioDescriptionCreator-Setup.exe, in the GitHub release, installs the app on Windows 10 or 11, for you only (no administrator password needed). SonaAudioDescriptionCreator-Windows.zip is the same app without an installer: unzip it and run SonaAudioDescriptionCreator.exe. Windows SmartScreen may warn that it doesn't know the app: choose More info, then Run anyway.

It is the same app with the same keys, made for NVDA, JAWS and Narrator. The descriptions are a list you move through with the arrow keys; the status line is read when it changes.

- ffmpeg, Whisper and Piper come with it, so nothing else needs installing.
- Voices: a Windows voice (built in, the default), or Piper (downloads 60 MB once).
- The offline AI needs Ollama, from ollama.com. Install it first, then choose the offline AI in Settings.
- Projects, models, voices and settings are kept in your Windows profile, in AppData\Roaming\Sona Audio Description Creator.
- Some movie files can't be played in the app's own player. Then save a described copy (Control E) and play it in any player, such as VLC.

Building it on Linux:

    nix-shell -p curl unzip zip nsis imagemagick nodejs --run windows/build.sh

The working part is windows/app/describer.js, the same steps as describer_core.py; the window is windows/app/www.

## Copyright note

Describing movies you own, for your own use, is fine. Do not share copies of whole movies with the descriptions mixed in, because the movie belongs to its makers. Sharing only the description text is much safer.

## Build and run

On NixOS:

    nix-build
    ./result/bin/sona-audio-description-creator

The tests need no internet and cost nothing. They run during the build. The window test uses a hidden screen with private folders and no sound:

    nix-shell -p ffmpeg-headless --run "tests/window_check.sh result/bin/sona-audio-description-creator"

Files are kept in ~/.local/share/sona-audio-description-creator: projects, downloaded models, and the voice cache. Settings are kept in ~/.config/sona-audio-description-creator/settings.json. Only you can read that file, because it can hold your API key.

## License

Sona Audio Description Creator
Copyright (C) 2026 Carol and Josh (jhdrummer3)

This is free software under the GNU Affero General Public License, version 3 or later. See LICENSE.
