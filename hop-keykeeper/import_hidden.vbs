' Import newly harvested TokenHarbor keys as OpenCode credentials - hidden.
' Runs from the "opencode-hop-keykeeper" scheduled task via wscript.exe.
Option Explicit
Dim sh, fso, root, py, script
Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

root   = fso.GetParentFolderName(WScript.ScriptFullName)
py     = "C:\Users\Bian\AppData\Local\Programs\Python\Python312\pythonw.exe"
script = root & "\import_keys.py"

If Not fso.FileExists(py) Then
  py = "C:\Users\Bian\AppData\Local\Programs\Python\Python312\python.exe"
End If

sh.Run """" & py & """ """ & script & """", 0, False
