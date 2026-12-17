Option Explicit

Dim fso, shell, scriptDir, projectDir, pythonExe, scriptPath, command

Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
projectDir = fso.GetParentFolderName(scriptDir)
pythonExe = projectDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pythonExe) Then
    pythonExe = "pythonw.exe"
End If
scriptPath = projectDir & "\main.py"
command = """" & pythonExe & """ """ & scriptPath & """ --agent"

Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = projectDir
shell.Run command, 0, False
Set shell = Nothing
Set fso = Nothing
