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
throw 'Login synchronization was retired. Use releases/FL-Rust-Wrapper-Setup.exe for session-based updates.'
