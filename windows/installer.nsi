; SPDX-License-Identifier: AGPL-3.0-or-later
; Sona Audio Description Creator for Windows: installs for this user only (no administrator rights needed).
Unicode true
!include "MUI2.nsh"
Name "Sona Audio Description Creator"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\Sona Audio Description Creator"
RequestExecutionLevel user
SetCompressor /SOLID lzma
!define UKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\SonaAudioDescriptionCreator"
!define MUI_ICON "${SRC}/resources/app/icon.ico"
!insertmacro MUI_PAGE_LICENSE "${SRC}/LICENSE.txt"
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\SonaAudioDescriptionCreator.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
Section
  SetOutPath "$INSTDIR"
  File /r "${SRC}/*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\Sona Audio Description Creator.lnk" "$INSTDIR\SonaAudioDescriptionCreator.exe" "" "$INSTDIR\resources\app\icon.ico"
  CreateShortcut "$DESKTOP\Sona Audio Description Creator.lnk" "$INSTDIR\SonaAudioDescriptionCreator.exe" "" "$INSTDIR\resources\app\icon.ico"
  WriteRegStr HKCU "${UKEY}" "DisplayName" "Sona Audio Description Creator"
  WriteRegStr HKCU "${UKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
SectionEnd
Section "Uninstall"
  Delete "$SMPROGRAMS\Sona Audio Description Creator.lnk"
  Delete "$DESKTOP\Sona Audio Description Creator.lnk"
  RMDir /r "$LOCALAPPDATA\Programs\Sona Audio Description Creator"
  DeleteRegKey HKCU "${UKEY}"
SectionEnd
