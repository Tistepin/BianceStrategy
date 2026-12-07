' ============================================================
'  Start the local dashboard in the BACKGROUND (no console window).
'  Double-click this file; the browser opens automatically.
'
'  The server keeps running after you close everything.
'  To stop it:  taskkill /FI "IMAGENAME eq pythonw.exe" /F
'
'  NOTE: keep this file pure ASCII (VBScript reads .vbs in ANSI).
' ============================================================

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")

' Project root = parent folder of the folder this script lives in (live\)
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
sh.CurrentDirectory = root

' Prefer pythonw.exe (no console). Fall back to whatever is on PATH.
py = "C:\Users\Tistben\AppData\Local\Programs\Python\Python311\pythonw.exe"
If Not fso.FileExists(py) Then py = "pythonw"

' Sanity check: can we even find the package?
If Not fso.FileExists(root & "\live\web.py") Then
    MsgBox "Cannot find " & root & "\live\web.py" & vbCrLf & _
           "Move this script back into the live folder.", 48, "Dashboard"
    WScript.Quit 1
End If

' 0 = hidden window, False = do not wait
On Error Resume Next
sh.Run """" & py & """ -m live.web", 0, False
If Err.Number <> 0 Then
    MsgBox "Failed to start pythonw:" & vbCrLf & Err.Description & vbCrLf & vbCrLf & _
           "Run this from a console to see the real error:" & vbCrLf & _
           "    cd /d " & root & vbCrLf & _
           "    python -m live.web", 16, "Dashboard"
    WScript.Quit 1
End If
On Error GoTo 0

' Give the server a moment, then open the browser.
WScript.Sleep 1500
sh.Run "http://127.0.0.1:8765/", 1, False
