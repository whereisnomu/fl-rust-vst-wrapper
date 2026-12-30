param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "windows-names.ps1")
foreach ($name in @("installer-build","payload","FL-Rust-Wrapper-Setup.exe","releases")) { Assert-WindowsFileName $name }
function Invoke-InstallerProcess([string]$File, [string[]]$Arguments) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $File
    $info.Arguments = ($Arguments | ForEach-Object { '"' + $_ + '"' }) -join ' '
    $info.WorkingDirectory = $root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $p = [Diagnostics.Process]::Start($info)
    if (!$p.WaitForExit(600000)) { $p.Kill(); throw "Installer build timed out" }
    $code = $p.ExitCode
    $p.Dispose()
    if ($code -ne 0) { throw "Installer process exited $code. See target/installer-build" }
}
$build = Join-Path $root ("target/installer-build/" + [Guid]::NewGuid().ToString("N"))
$payload = Join-Path $build "payload"
New-Item -ItemType Directory -Force -Path $payload | Out-Null
foreach ($name in @("FL Rust Wrapper.vst3","FL Rust Wrapper Effect.vst3")) {
    $src = Join-Path $root "dist/$name"
    if (!(Test-Path -LiteralPath (Join-Path $src "Contents/x86_64-win/fl-wrapper-worker-x86.exe"))) { throw "Build both bundles first" }
    Copy-Item -LiteralPath $src -Destination (Join-Path $payload $name) -Recurse
}
Invoke-InstallerProcess $Python @((Join-Path $root "scripts/release_check.py"),"--write-manifest",$payload)
$release = Join-Path $root "releases"
New-Item -ItemType Directory -Force -Path $release | Out-Null
Invoke-InstallerProcess $Python @("-m","PyInstaller","--noconfirm","--onefile","--windowed",
    "--name","FL-Rust-Wrapper-Setup","--paths",(Join-Path $root "scripts"),
    "--add-data",($payload + ";payload"),"--distpath",(Join-Path $build "compiled"),"--workpath",(Join-Path $build "work"),
    "--specpath",$build,(Join-Path $root "installer/installer.py"))
$exe = Join-Path $build "compiled/FL-Rust-Wrapper-Setup.exe"
Invoke-InstallerProcess $exe @("--self-test")
$hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
Copy-Item -LiteralPath $exe -Destination (Join-Path $release "FL-Rust-Wrapper-Setup.exe") -Force
[IO.File]::WriteAllText((Join-Path $release "FL-Rust-Wrapper-Setup.sha256"), ($hash + "  FL-Rust-Wrapper-Setup.exe" + [Environment]::NewLine))
Write-Output "Installer verified: $exe"
