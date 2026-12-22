Option Explicit

Dim fso, shell, repoRoot, venvPythonw, systemPythonw, cmd, pythonExe
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

repoRoot = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
shell.CurrentDirectory = repoRoot

venvPythonw = fso.BuildPath(repoRoot, ".venv\Scripts\pythonw.exe")
systemPythonw = "pythonw.exe"

If fso.FileExists(venvPythonw) Then
  pythonExe = """" & venvPythonw & """"
Else
  pythonExe = systemPythonw
End If

cmd = pythonExe & " """ & fso.BuildPath(repoRoot, "main.py") & """ --tray"
shell.Run cmd, 0, False
