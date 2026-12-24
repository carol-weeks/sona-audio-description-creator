#!/usr/bin/env bash
# Private window test for Sona Audio Description Creator.
# Hidden Xvfb screen, own D-Bus session, own folders, and all sound goes to
# a silent sink. Never touches the real desktop, sound or screen reader.
# Usage: tests/window_check.sh PATH_TO/bin/sona-audio-description-creator
set -u
APP=$1
T=$(mktemp -d /tmp/smdw.XXXX)
mkdir -p "$T/run" "$T/home" && chmod 700 "$T/run"
export XDG_RUNTIME_DIR=$T/run
export HOME=$T/home
export XDG_CONFIG_HOME=$T/home/.config
export XDG_DATA_HOME=$T/home/.local/share
export NO_AT_BRIDGE=1
# No real sound output: every audio sink but the silent one is switched off.
export GST_PLUGIN_FEATURE_RANK="pulsesink:NONE,alsasink:NONE,pipewiresink:NONE,jackaudiosink:NONE,osssink:NONE,oss4sink:NONE,openalsink:NONE"
unset WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS DISPLAY PULSE_SERVER
case "$XDG_RUNTIME_DIR$HOME$XDG_CONFIG_HOME$XDG_DATA_HOME" in
  *"/home/carol"*) echo "test folders are not private"; exit 1;;
esac
# A small movie, a subtitle file, and settings that use the robot voice.
FF=$(command -v ffmpeg) || { echo "run inside: nix-shell -p ffmpeg-headless"; exit 1; }
"$FF" -v error -f lavfi -i testsrc=size=320x240:rate=10:duration=20 -f lavfi -i sine=frequency=300:duration=20 \
  -c:v mpeg4 -c:a aac -shortest "$T/Window Test.mp4"
printf '1\n00:00:00,500 --> 00:00:02,000\nHi.\n\n2\n00:00:09,000 --> 00:00:10,000\nLook!\n' > "$T/Window Test.srt"
mkdir -p "$XDG_CONFIG_HOME/sona-audio-description-creator"
echo '{"engine":"claude","api_key":"","voice":"espeak"}' > "$XDG_CONFIG_HOME/sona-audio-description-creator/settings.json"
Xvfb :88 -screen 0 1280x900x24 -nolisten tcp >/dev/null 2>&1 & XPID=$!
export DISPLAY=:88
sleep 1
fail=0
dbus-run-session -- bash -c '
  focus() { local w; w=$(xdotool search --name "$1" | head -1); [ -n "$w" ] && xdotool windowfocus --sync $w; }
  "$0" "$1" & APID=$!
  sleep 6
  W=$(xdotool search --name "Sona Audio Description Creator$" | head -1)
  [ -n "$W" ] || { echo "window did not open"; kill $APID; exit 1; }
  echo "window: $(xdotool getwindowname $W)"
  xdotool windowfocus --sync $W
  xdotool key F1; sleep 1
  focus "^Keys$" && echo "help opened"; xdotool key Return; sleep 1
  focus "Sona Audio Description Creator$"
  # Describe without a key: the app must explain that a key is needed.
  xdotool key F5; sleep 2
  focus "^An API key is needed$" && echo "key message shown"; xdotool key Return; sleep 1
  focus "Sona Audio Description Creator$"
  xdotool key ctrl+comma; sleep 2
  focus "^Settings$" && echo "settings opened"; xdotool key Escape; sleep 1
  focus "Sona Audio Description Creator$"
  xdotool key ctrl+q; sleep 3
  if kill -0 $APID 2>/dev/null; then echo "window did not close"; kill $APID; exit 1; fi
  echo "closed"
' "$APP" "$T/Window Test.mp4" || fail=1
kill $XPID; wait $XPID 2>/dev/null
ls "$XDG_DATA_HOME/sona-audio-description-creator/projects" >/dev/null 2>&1 && echo "project file made"
rm -rf "$T"
[ -S /run/user/1000/at-spi/bus_0 ] && echo "real accessibility bus still there" || echo "WARNING: accessibility bus missing"
exit $fail
