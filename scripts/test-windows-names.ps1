$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-names.ps1")
foreach ($name in @("FL Rust Wrapper.vst3", "WORKLOG.xml", "normal-name.txt")) {
    Assert-WindowsFileName $name
}
foreach ($name in @("", ".", "..", "CON.txt", "LPT1", "COM1 .txt", "bad:name", "bad/name", "bad.", "bad ", ("x" * 256))) {
    $rejected = $false
    try { Assert-WindowsFileName $name } catch { $rejected = $true }
    if (!$rejected) { throw "Invalid component accepted: '$name'" }
}
Write-Output "Windows filename checks passed"
