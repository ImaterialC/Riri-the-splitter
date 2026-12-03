Option Explicit

Dim shell, files, root, batch, arguments, index, command
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")

root = files.GetParentFolderName(WScript.ScriptFullName)
batch = files.BuildPath(root, "run_gui.bat")

arguments = ""
For index = 0 To WScript.Arguments.Count - 1
    arguments = arguments & " " & QuoteArgument(WScript.Arguments(index))
Next

' Hide the command wrapper entirely. run_gui.bat then detaches pythonw/pyw.
command = "cmd.exe /d /c " & QuoteArgument(batch) & arguments
shell.Run command, 0, False

Function QuoteArgument(value)
    QuoteArgument = Chr(34) & Replace(CStr(value), Chr(34), Chr(34) & Chr(34)) & Chr(34)
End Function
