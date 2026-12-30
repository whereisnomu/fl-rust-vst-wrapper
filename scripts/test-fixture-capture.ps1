param([string]$Cargo = "cargo")
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'windows-names.ps1')

function Invoke-HiddenCaptureTest($Executable, $Arguments, $CapturePath) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $Executable
    $info.WorkingDirectory = $root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($arg in $Arguments) { $info.ArgumentList.Add($arg) }
    foreach ($key in @('FL_FIXTURE_CAPTURE','FL_FIXTURE_CAPTURE_FRAMES','FL_FIXTURE_CAPTURE_TRIGGER','FL_FIXTURE_FAULT','FL_FIXTURE_LATENCY')) {
        $info.Environment.Remove($key) | Out-Null
    }
    if ($CapturePath) {
        $info.Environment['FL_FIXTURE_CAPTURE'] = $CapturePath
        $info.Environment['FL_FIXTURE_CAPTURE_FRAMES'] = '2048'
        $info.Environment['FL_FIXTURE_CAPTURE_TRIGGER'] = '1'
    }
    $process = [Diagnostics.Process]::Start($info)
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (!$process.WaitForExit(120000)) {
        $process.Kill($true)
        $process.WaitForExit()
        throw 'Capture test timed out'
    }
    $out = $stdout.GetAwaiter().GetResult()
    $err = $stderr.GetAwaiter().GetResult()
    $code = $process.ExitCode
    $process.Dispose()
    if ($code) { throw "Process exited $code. $err $out" }
    return $out
}

$null = Invoke-HiddenCaptureTest $Cargo @('test','--locked','-p','fl-fixture','--features','effect')
$null = Invoke-HiddenCaptureTest $Cargo @('build','--locked','-p','fl-fixture','--features','effect','--release')
& (Join-Path $PSScriptRoot 'bundle.ps1') -CaptureFixture | Out-Null
$bundle = (Resolve-Path -LiteralPath (Join-Path $root 'target/fixture-capture/FL Wrapper Test Effect.vst3')).Path
$probe = (Resolve-Path -LiteralPath (Join-Path $root 'target/release/fl-probe.exe')).Path
$base = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$name = 'fl-capture-test-' + [Guid]::NewGuid().ToString('N')
foreach ($component in @($name,'fl-fixture-capture.wav')) {
    Assert-WindowsFileName $component
}
$temp = Join-Path $base $name
if (Test-Path -LiteralPath $temp) { throw 'Temporary directory already exists' }
New-Item -ItemType Directory -Path $temp | Out-Null
try {
    $capture = Join-Path $temp 'fl-fixture-capture.wav'
    $null = Invoke-HiddenCaptureTest $probe @($bundle,'--fixture','--effect','--block128') $capture
    $result = Invoke-HiddenCaptureTest (Get-Command python).Source @(
        (Join-Path $PSScriptRoot 'analyze_fixture_capture.py'),$capture)
    [xml]$xml = $result
    if ([long]$xml.'fixture-capture'.frames -ne 2048 -or [double]$xml.'fixture-capture'.peak_left -lt 0.1) {
        throw "Unexpected capture. $result"
    }
    Write-Output $result
} finally {
    $resolved = (Resolve-Path -LiteralPath $temp).Path
    $expected = [IO.Path]::GetFullPath((Join-Path $base $name))
    if ($resolved -ne $expected -or (Split-Path -Parent $resolved) -ne $base.TrimEnd('\')) {
        throw "Refusing to remove unexpected path $resolved"
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
