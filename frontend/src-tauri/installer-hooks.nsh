; Retire the previous product entry only when upgrading its exact install folder.
; App identifier, executables and data directory keep their existing identities.
!macro NSIS_HOOK_POSTINSTALL
  Push $R0
  Push $R1
  Push $R2
  ReadRegStr $R0 SHCTX "Software\Microsoft\Windows\CurrentVersion\Uninstall\Douyin Analyst" "InstallLocation"
  ReadRegStr $R1 SHCTX "Software\Microsoft\Windows\CurrentVersion\Uninstall\Douyin Analyst" "MainBinaryName"
  ${If} $R0 == '$\"$INSTDIR$\"'
  ${AndIf} $R1 == "${MAINBINARYNAME}.exe"
    !insertmacro IsShortcutTarget "$DESKTOP\Douyin Analyst.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $R2
    ${If} $R2 = 1
      Delete "$DESKTOP\Douyin Analyst.lnk"
    ${EndIf}
    !insertmacro IsShortcutTarget "$SMPROGRAMS\Douyin Analyst.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $R2
    ${If} $R2 = 1
      Delete "$SMPROGRAMS\Douyin Analyst.lnk"
    ${EndIf}
    DeleteRegKey SHCTX "Software\Microsoft\Windows\CurrentVersion\Uninstall\Douyin Analyst"
  ${EndIf}
  Pop $R2
  Pop $R1
  Pop $R0
!macroend
