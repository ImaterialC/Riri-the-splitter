Option Explicit

Dim shell, files, arguments, index, batch, command
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
batch = files.BuildPath(files.GetParentFolderName(WScript.ScriptFullName), "run_gui.bat")

arguments = ""
For index = 0 To WScript.Arguments.Count - 1
    arguments = arguments & " " & QuoteArgument(WScript.Arguments(index))
Next

command = "cmd.exe /d /c " & Chr(34) & QuoteArgument(batch) & arguments & Chr(34)
shell.Run command, 0, False

Function QuoteArgument(value)
    QuoteArgument = Chr(34) & Replace(CStr(value), Chr(34), Chr(34) & Chr(34)) & Chr(34)
End Function
