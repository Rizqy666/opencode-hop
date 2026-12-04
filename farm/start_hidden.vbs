' Launch start.ps1 with a truly hidden window (no console flash).
Option Explicit
Dim sh, root, cmd
Set sh = CreateObject("WScript.Shell")
root = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
cmd = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & root & "\start.ps1"""
sh.Run cmd, 0, False
