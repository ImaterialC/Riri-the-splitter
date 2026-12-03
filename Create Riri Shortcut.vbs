Option Explicit

Dim shell, files, repoRoot, launcherPath, iconPath, desktopPath, linkPath, shortcut
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")

repoRoot = files.GetParentFolderName(WScript.ScriptFullName)
launcherPath = files.BuildPath(repoRoot, "run_gui.vbs")
iconPath = files.BuildPath(repoRoot, "Riri.ico")

If Not files.FileExists(launcherPath) Then
    MsgBox "Could not find run_gui.vbs beside this script.", vbExclamation, "Riri Splitter"
    WScript.Quit 1
End If

If Not files.FileExists(iconPath) Then
    MsgBox "Could not find Riri.ico beside this script.", vbExclamation, "Riri Splitter"
    WScript.Quit 1
End If

desktopPath = shell.SpecialFolders("Desktop")
linkPath = files.BuildPath(desktopPath, "Riri Splitter.lnk")
Set shortcut = shell.CreateShortcut(linkPath)
shortcut.TargetPath = launcherPath
shortcut.WorkingDirectory = repoRoot
shortcut.IconLocation = iconPath & ",0"
shortcut.Description = "Launch Riri Splitter"
shortcut.WindowStyle = 1
shortcut.Save

MsgBox "Created desktop shortcut:" & vbCrLf & linkPath, vbInformation, "Riri Splitter"
