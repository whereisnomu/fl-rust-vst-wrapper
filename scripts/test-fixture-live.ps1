param([string]$Cargo = "cargo")
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'windows-names.ps1')

function Invoke-HiddenLiveTest($Executable, $Arguments, $LocalData) {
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
    if ($LocalData) { $info.Environment['LOCALAPPDATA'] = $LocalData }
    $process = [Diagnostics.Process]::Start($info)
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (!$process.WaitForExit(180000)) {
        $process.Kill($true)
        $process.WaitForExit()
        throw 'Live fixture test timed out'
    }
    $out = $stdout.GetAwaiter().GetResult()
    $err = $stderr.GetAwaiter().GetResult()
    $code = $process.ExitCode
    $process.Dispose()
    if ($code) { throw "Process exited $code. $err $out" }
    return $out
}

$null = Invoke-HiddenLiveTest $Cargo @('build','--locked','-p','fl-fixture','--features','live-capture','--release','--target-dir','target/fixture-live-build')
& (Join-Path $PSScriptRoot 'bundle.ps1') -LiveFixture | Out-Null
$bundle = (Resolve-Path -LiteralPath (Join-Path $root 'target/fixture-live/FL Wrapper Test Effect.vst3')).Path
$probe = (Resolve-Path -LiteralPath (Join-Path $root 'target/release/fl-probe.exe')).Path
$base = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$name = 'fl-fixture-live-' + [Guid]::NewGuid().ToString('N')
foreach ($component in @($name,'FLWrapperTest','pdc-capture.txt','pdc-capture.wav')) { Assert-WindowsFileName $component }
$temp = Join-Path $base $name
if (Test-Path -LiteralPath $temp) { throw 'Temporary directory already exists' }
[IO.Directory]::CreateDirectory((Join-Path $temp 'FLWrapperTest')) | Out-Null
try {
    $capture = Join-Path $temp 'pdc-capture.wav'
    $control = Join-Path $temp 'FLWrapperTest/pdc-capture.txt'
    [IO.File]::WriteAllText($control, $capture)
    $null = Invoke-HiddenLiveTest $probe @($bundle,'--fixture','--effect','--block128') $temp
    $result = Invoke-HiddenLiveTest (Get-Command python).Source @(
        (Join-Path $PSScriptRoot 'analyze_fixture_capture.py'),$capture)
    [xml]$xml = $result
    if ([long]$xml.'fixture-capture'.frames -lt 2048 -or
        [long]$xml.'fixture-capture'.dropped_frames -ne 0 -or
        [double]$xml.'fixture-capture'.peak_left -lt 0.1) {
        throw "Unexpected capture. $result"
    }
    Write-Output $result
} finally {
    $resolved = (Resolve-Path -LiteralPath $temp).Path
    $expected = [IO.Path]::GetFullPath((Join-Path $base $name))
    if ($resolved -ne $expected -or (Split-Path -Parent $resolved) -ne $base) {
        throw "Refusing to remove unexpected path $resolved"
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
