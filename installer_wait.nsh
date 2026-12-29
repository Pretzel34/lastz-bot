; Wait for a running copy of the app to release its exe before overwriting it.
;
; A silent (/S) install skips a locked file without any error, yet still records
; the new version in the registry, so the app offers the same update forever
; (v1.0.70). The updater starts us ~3s after the app asks to close, which is not
; always long enough.
!include LogicLib.nsh

!macro WaitForWritable PATH SECONDS
  StrCpy $1 0
  ${DoWhile} ${FileExists} "${PATH}"
    ClearErrors
    FileOpen $0 "${PATH}" a          ; fails while the exe is running
    ${IfNot} ${Errors}
      FileClose $0
      ${ExitDo}
    ${EndIf}
    ${If} $1 >= ${SECONDS}
      !ifndef TEST_NO_DIALOG
        ; No /SD on purpose: this must be visible during a silent update
        MessageBox MB_OK|MB_ICONEXCLAMATION "Last Z Bot is still running, so the update was not installed.$\r$\n$\r$\nClose it completely, then run this installer again."
      !endif
      SetErrorLevel 2
      Abort
    ${EndIf}
    Sleep 1000
    IntOp $1 $1 + 1
  ${Loop}
!macroend
