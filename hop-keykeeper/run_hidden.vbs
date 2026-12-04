' Launch hop_keykeeper.py with a truly hidden window (no console flash).
' Used by the "opencode-hop-keykeeper" scheduled task via wscript.exe.
Option Explicit
Dim sh, fso, root, py, script
Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

root   = fso.GetParentFolderName(WScript.ScriptFullName)
py     = "C:\Users\Bian\AppData\Local\Programs\Python\Python312\pythonw.exe"
script = root & "\hop_keykeeper.py"

' Prefer pythonw.exe (windowless). Fall back to python.exe hidden if missing.
If Not fso.FileExists(py) Then
  py = "C:\Users\Bian\AppData\Local\Programs\Python\Python312\python.exe"
End If

sh.Run """" & py & """ """ & script & """", 0, False
