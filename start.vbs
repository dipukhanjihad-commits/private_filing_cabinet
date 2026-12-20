' Starts the Private Filing Cabinet without a console window.
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
python = dir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(python) Then python = "pythonw"
shell.Run """" & python & """ """ & dir & "\app.py""", 0, False
