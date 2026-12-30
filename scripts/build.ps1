param([string]$Cargo = "cargo")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
& (Join-Path $PSScriptRoot "test-windows-names.ps1")
function Invoke-WorkspaceCargo([string[]]$Arguments) {
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $Cargo
    $info.WorkingDirectory = $root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($arg in $Arguments) { $info.ArgumentList.Add($arg) }
    $process = [System.Diagnostics.Process]::Start($info)
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    $process.WaitForExit()
    Write-Output $stdout.GetAwaiter().GetResult()
    Write-Output $stderr.GetAwaiter().GetResult()
    $code = $process.ExitCode
    $process.Dispose()
    if ($code -ne 0) { throw "Cargo exited with code $code" }
}
Invoke-WorkspaceCargo @("fmt","--all","--","--check")
Invoke-WorkspaceCargo @("test","--workspace","--locked")
Invoke-WorkspaceCargo @("build","--workspace","--release","--locked")
Invoke-WorkspaceCargo @("build","--release","--locked","--target","i686-pc-windows-msvc","-p","fl-engine","--bin","fl-wrapper-worker")
& (Join-Path $PSScriptRoot "bundle.ps1")
Invoke-WorkspaceCargo @("build","-p","fl-wrapper","-p","fl-fixture","--features","fl-wrapper/effect,fl-fixture/effect","--release","--locked")
& (Join-Path $PSScriptRoot "bundle.ps1") -Effect
Invoke-WorkspaceCargo @("build","-p","fl-fixture","--features","delayed","--release","--locked")
& (Join-Path $PSScriptRoot "bundle.ps1") -DelayedFixture
