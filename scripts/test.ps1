param([switch]$Record, [switch]$Editor)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$probe = (Resolve-Path -LiteralPath (Join-Path $root "target/release/fl-probe.exe")).Path
$lifecycle = (Resolve-Path -LiteralPath (Join-Path $root "target/release/fl-lifecycle.exe")).Path
$fixture = (Resolve-Path -LiteralPath (Join-Path $root "dist/FL Wrapper Test.vst3")).Path
$wrapper = (Resolve-Path -LiteralPath (Join-Path $root "dist/FL Rust Wrapper.vst3")).Path
$fixtureFx = (Resolve-Path -LiteralPath (Join-Path $root "dist/FL Wrapper Test Effect.vst3")).Path
$fixtureDelayed = (Resolve-Path -LiteralPath (Join-Path $root "dist/FL Wrapper Test Delayed.vst3")).Path
$wrapperFx = (Resolve-Path -LiteralPath (Join-Path $root "dist/FL Rust Wrapper Effect.vst3")).Path
$cases = @(
    @{ Name="direct-instrument"; Exe=$probe; Args=@($fixture,"--fixture","--block128") },
    @{ Name="direct-effect"; Exe=$probe; Args=@($fixtureFx,"--fixture","--effect","--block128") },
    @{ Name="wrapped-instrument"; Exe=$probe; Args=@($fixture,"--wrapped",$wrapper,"--fixture","--block128") },
    @{ Name="direct-delayed-instrument"; Exe=$probe; Args=@($fixtureDelayed,"--fixture","--fixture-delay512","--block128") },
    @{ Name="wrapped-delayed-instrument"; Exe=$probe; Args=@($fixtureDelayed,"--wrapped",$wrapper,"--fixture","--fixture-delay512","--block128") },
    @{ Name="wrapped-effect"; Exe=$probe; Args=@($fixtureFx,"--wrapped",$wrapperFx,"--fixture","--effect","--block128") },
    @{ Name="direct-midi-cc"; Exe=$probe; Args=@($fixtureFx,"--fixture","--effect","--block128","--midi-cc-test") },
    @{ Name="wrapped-midi-cc"; Exe=$probe; Args=@($fixtureFx,"--wrapped",$wrapperFx,"--fixture","--effect","--block128","--midi-cc-test") },
    @{ Name="direct-variable-blocks"; Exe=$probe; Args=@($fixtureFx,"--fixture","--effect","--block128","--variable-blocks") },
    @{ Name="wrapped-variable-blocks"; Exe=$probe; Args=@($fixtureFx,"--wrapped",$wrapperFx,"--fixture","--effect","--block128","--variable-blocks") },
    @{ Name="direct-plugin-latency"; Exe=$probe; Args=@($fixtureFx,"--fixture","--effect","--block128"); Latency="64" },
    @{ Name="wrapped-plugin-latency"; Exe=$probe; Args=@($fixtureFx,"--wrapped",$wrapperFx,"--fixture","--effect","--block128"); Latency="64" },
    @{ Name="wrapped-reopen"; Exe=$probe; Args=@($fixtureFx,"--wrapped",$wrapperFx,"--fixture","--effect","--block128","--reopen-test") },
    @{ Name="staged-parameter"; Exe=$lifecycle; Args=@($fixture,"--stage-test") },
    @{ Name="internal-analyzer"; Exe=$lifecycle; Args=@($fixture,"--analysis-test") },
    @{ Name="wrapped-crash"; Exe=$probe; Args=@($fixture,"--wrapped",$wrapper,"--fault-test","--block128"); Fault="crash" },
    @{ Name="wrapped-hang"; Exe=$probe; Args=@($fixture,"--wrapped",$wrapper,"--fault-test","--block128"); Fault="hang" },
    @{ Name="shutdown-hang"; Exe=$lifecycle; Args=@($fixture); Fault="shutdown-hang" }
)
if ($Editor) {
    $uiProbe = (Resolve-Path -LiteralPath (Join-Path $root "target/release/fl-ui-probe.exe")).Path
    $engineEditor = (Resolve-Path -LiteralPath (Join-Path $root "target/release/fl-engine-editor-probe.exe")).Path
    $module = (Resolve-Path -LiteralPath (Join-Path $wrapper "Contents/x86_64-win/FL Rust Wrapper.vst3")).Path
    $moduleFx = (Resolve-Path -LiteralPath (Join-Path $wrapperFx "Contents/x86_64-win/FL Rust Wrapper Effect.vst3")).Path
    $cases += @{ Name="packaged-editor"; Exe=$uiProbe; Args=@($module,$fixture,$moduleFx) }
    $cases += @{ Name="catalog-editor"; Exe=$uiProbe; Args=@($module,$fixture); Catalog=(Join-Path $root "dist") }
    $cases += @{ Name="packaged-editor-latency"; Exe=$uiProbe; Args=@($module,$fixture); Latency="64" }
    $cases += @{ Name="packaged-editor-delayed-fixture"; Exe=$uiProbe; Args=@($module,$fixtureDelayed); ExpectedLatency="512" }
    $cases += @{ Name="embedded-worker-editor"; Exe=$engineEditor; Args=@($fixture) }
    $cases += @{ Name="compact-editor-capture"; Exe=$uiProbe; Args=@($moduleFx); Compact=$true }
}
if ($Record) {
    $outDir = Join-Path $root ("evidence/fixture-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
}
foreach ($case in $cases) {
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $case.Exe
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($arg in $case.Args) { $info.ArgumentList.Add($arg) }
    foreach ($key in @("FL_FIXTURE_FAULT","FL_FIXTURE_LATENCY","FL_FIXTURE_CAPTURE","FL_FIXTURE_CAPTURE_FRAMES","FL_FIXTURE_CAPTURE_TRIGGER","FL_WRAPPER_PLUGIN","FL_WRAPPER_CLASS_ID","FL_WRAPPER_TRACE","FL_WRAPPER_HEADLESS_ANALYSIS","FL_WRAPPER_WORKER","FL_WRAPPER_VST3_PATHS","FL_PROBE_CATALOG","FL_PROBE_EXPECT_LATENCY")) {
        $info.Environment.Remove($key) | Out-Null
    }
    foreach ($key in @("FL_PROBE_COMPACT", "FL_PROBE_NATIVE_GUI", "FL_PROBE_SLOW_GUI", "FL_PROBE_DPI", "FL_FIXTURE_QUEUE")) {
        $info.Environment.Remove($key) | Out-Null
    }
    if ($case.Compact) {
        $info.Environment["FL_FIXTURE_QUEUE"] = "1"
        $info.Environment["FL_PROBE_COMPACT"] = "1"
        $info.Environment["FL_WRAPPER_PLUGIN"] = Join-Path $fixtureFx "Contents/x86_64-win/FL Wrapper Test Effect.vst3"
        $info.Environment["FL_WRAPPER_CLASS_ID"] = "53544c4610540201a174824101000002"
    }
    if ($case.Fault) { $info.Environment["FL_FIXTURE_FAULT"] = $case.Fault }
    if ($case.Latency) { $info.Environment["FL_FIXTURE_LATENCY"] = $case.Latency }
    if ($case.ExpectedLatency) { $info.Environment["FL_PROBE_EXPECT_LATENCY"] = $case.ExpectedLatency }
    if ($case.Catalog) {
        $info.Environment["FL_WRAPPER_VST3_PATHS"] = $case.Catalog
        $info.Environment["FL_PROBE_CATALOG"] = "1"
    }
    $process = [System.Diagnostics.Process]::Start($info)
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    $timeout = !$process.WaitForExit(30000)
    if ($timeout) { $process.Kill($true); $process.WaitForExit() }
    $out = $stdout.GetAwaiter().GetResult()
    $err = $stderr.GetAwaiter().GetResult()
    Write-Output ("case=" + $case.Name + " timeout=" + $timeout + " exit=" + $process.ExitCode)
    Write-Output $out
    if ($err) { Write-Output $err }
    if ($Record) {
        [System.IO.File]::WriteAllText((Join-Path $outDir ($case.Name + ".out.txt")), $out)
        [System.IO.File]::WriteAllText((Join-Path $outDir ($case.Name + ".err.txt")), $err)
    }
    $exitCode = $process.ExitCode
    $process.Dispose()
    if ($timeout -or $exitCode -ne 0) { throw ("Failed: " + $case.Name) }
}

# The headless analyzer publishes metrics to an explicitly enabled trace sink.
. (Join-Path $PSScriptRoot 'windows-names.ps1')
$traceName = 'fl-wrapper-analysis-' + [Guid]::NewGuid().ToString('N') + '.txt'
Assert-WindowsFileName $traceName
$tracePath = Join-Path ([IO.Path]::GetTempPath()) $traceName
$reservation = [IO.File]::Open($tracePath, [IO.FileMode]::CreateNew)
$reservation.Dispose()
$process = $null
try {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $lifecycle
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.ArgumentList.Add($fixture)
    $info.ArgumentList.Add('--headless-analysis-test')
    $info.Environment['FL_WRAPPER_TRACE'] = $tracePath
    $info.Environment['FL_WRAPPER_HEADLESS_ANALYSIS'] = '1'
    $process = [Diagnostics.Process]::Start($info)
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (!$process.WaitForExit(30000)) { $process.Kill($true); $process.WaitForExit(); throw 'Headless analysis timed out' }
    $out = $stdout.GetAwaiter().GetResult()
    $err = $stderr.GetAwaiter().GetResult()
    if ($process.ExitCode -ne 0) { throw "Headless analysis failed: $err $out" }
    $trace = [IO.File]::ReadAllText($tracePath)
    $matches = [regex]::Matches($trace, 'analysis_v1 module=host enabled=true frames=(\d+) peak_l=([0-9.]+)')
    $valid = @($matches | Where-Object { [long]$_.Groups[1].Value -gt 0 -and [double]$_.Groups[2].Value -gt 0.05 })
    if (!$valid.Count) { throw 'No positive headless metrics in trace' }
    Write-Output "case=headless-analysis timeout=False exit=0"
    Write-Output $out
    if ($Record) { [IO.File]::WriteAllText((Join-Path $outDir 'headless-analysis.trace.txt'), $trace) }
} finally {
    if ($null -ne $process) { $process.Dispose() }
    [IO.File]::Delete($tracePath)
}

