# Sona Movie Describer
# Copyright (C) 2026 Carol and Josh (jhdrummer3)
# License: GNU AGPL version 3 or later.
{ pkgs ? import <nixpkgs> { } }:

let
  gst = pkgs.gst_all_1;
  goodWithGtk = gst.gst-plugins-good.override { gtkSupport = true; };
in
pkgs.python3Packages.buildPythonApplication {
  pname = "sona-movie-describer";
  version = "1.0.0";
  format = "other";
  src = pkgs.lib.cleanSource ./.;
  nativeBuildInputs = [ pkgs.wrapGAppsHook3 pkgs.gobject-introspection ];
  buildInputs = [
    pkgs.gtk3 pkgs.at-spi2-core pkgs.gsettings-desktop-schemas
    gst.gstreamer gst.gst-plugins-base goodWithGtk gst.gst-plugins-bad gst.gst-libav
  ];
  propagatedBuildInputs = [ pkgs.python3Packages.pygobject3 pkgs.python3Packages.anthropic ];
  nativeCheckInputs = [ pkgs.ffmpeg-headless ];
  dontWrapGApps = true;
  doCheck = true;
  checkPhase = "HOME=$TMPDIR XDG_DATA_HOME=$TMPDIR/data XDG_CONFIG_HOME=$TMPDIR/config python3 tests/test_core.py";
  installPhase = ''
    install -Dm644 describer_core.py $out/${pkgs.python3.sitePackages}/describer_core.py
    install -Dm755 movie_describer.py $out/bin/sona-movie-describer
    install -Dm644 sona-movie-describer.desktop $out/share/applications/sona-movie-describer.desktop
  '';
  preFixup = ''
    makeWrapperArgs+=(
      "''${gappsWrapperArgs[@]}"
      --set-default MD_FFMPEG "${pkgs.ffmpeg}/bin/ffmpeg"
      --set-default MD_FFPROBE "${pkgs.ffmpeg}/bin/ffprobe"
      --set-default MD_WHISPER_CLI "${pkgs.whisper-cpp}/bin/whisper-cli"
      --set-default MD_OLLAMA "${pkgs.ollama}/bin/ollama"
      --set-default MD_PIPER "${pkgs.piper-tts}/bin/piper"
      --set-default MD_ESPEAK_NG "${pkgs.espeak-ng}/bin/espeak-ng"
    )
  '';
  meta = {
    description = "Make audio description for movies, for blind and low-vision viewers";
    license = pkgs.lib.licenses.agpl3Plus;
    mainProgram = "sona-movie-describer";
  };
}
