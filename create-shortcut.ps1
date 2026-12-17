# Makes "My Duet" shortcuts on the Desktop and in the Start menu.
$app = $PSScriptRoot
$ws = New-Object -ComObject WScript.Shell
foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    $s = $ws.CreateShortcut((Join-Path $d 'My Duet.lnk'))
    $s.TargetPath = Join-Path $app '.venv\Scripts\pythonw.exe'
    $s.Arguments = '"' + (Join-Path $app 'desktop.py') + '"'
    $s.WorkingDirectory = $app
    $s.IconLocation = (Join-Path $app 'static\icon.ico') + ',0'
    $s.Description = 'My Duet'
    $s.Save()
}
