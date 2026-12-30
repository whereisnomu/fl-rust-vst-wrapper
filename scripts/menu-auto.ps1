param([switch]$Disable)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$scriptFile = Join-Path $PSScriptRoot 'menu_watch.pyw'
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'FL Rust Menu.lnk'
$arguments = '"'+$scriptFile+'" "'+$link+'"'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
if ((Test-Path -LiteralPath $link) -and $shortcut.Arguments -ne $arguments) {throw 'Foreign shortcut'}
if ($Disable) {
    if (Test-Path -LiteralPath $link) {Remove-Item -LiteralPath $link}
    return
}
$python = (Get-Command pythonw.exe).Source
$shortcut.TargetPath = $python
$shortcut.Arguments = $arguments
$shortcut.WorkingDirectory = $root
$shortcut.Description = 'FL Rust Menu - update new favourites only while FL is closed'
$shortcut.Save()
$info = [Diagnostics.ProcessStartInfo]::new($python,$arguments)
$info.WorkingDirectory=$root
$info.UseShellExecute=$false
$info.CreateNoWindow=$true
[Diagnostics.Process]::Start($info) | Out-Null
