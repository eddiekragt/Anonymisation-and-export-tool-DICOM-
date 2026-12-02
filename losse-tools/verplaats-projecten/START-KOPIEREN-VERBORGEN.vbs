Set fso = CreateObject("Scripting.FileSystemObject")
scriptFolder = fso.GetParentFolderName(WScript.ScriptFullName)
psScript = scriptFolder & "\KOPIEER-PROJECTEN-NAAR-SHARE.ps1"

command = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & psScript & """"

Set shell = CreateObject("WScript.Shell")
shell.Run command, 0, False
