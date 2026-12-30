param(
    [Parameter(Mandatory)][string]$Plugin,
    [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Label = "plugin",
    [ValidateRange(1,10)][int]$Runs = 2,
    [ValidateRange(10,300)][int]$TimeoutSeconds = 75
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$target = (Resolve-Path -LiteralPath $Plugin).Path
$wrapper = (Resolve-Path -LiteralPath (Join-Path $root "dist/FL Rust Wrapper.vst3")).Path
$probe = (Resolve-Path -LiteralPath (Join-Path $root "target/release/fl-probe.exe")).Path
$lifecycle = (Resolve-Path -LiteralPath (Join-Path $root "target/release/fl-lifecycle.exe")).Path
$outDir = Join-Path $root "evidence"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$failed = $false
foreach ($run in 1..$Runs) {
    foreach ($mode in @("direct","wrapped","engine")) {
        $prefix = Join-Path $outDir "$Label-$stamp-$run-$mode"
        $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
        $startInfo.FileName = if ($mode -eq "engine") { $lifecycle } else { $probe }
        $startInfo.UseShellExecute = $false
        $startInfo.CreateNoWindow = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        foreach ($key in @("FL_FIXTURE_FAULT","FL_FIXTURE_LATENCY","FL_WRAPPER_PLUGIN","FL_WRAPPER_CLASS_ID","FL_WRAPPER_WORKER","FL_WRAPPER_TRACE")) {
            $startInfo.Environment.Remove($key) | Out-Null
        }
        $startInfo.ArgumentList.Add($target)
        if ($mode -ne "engine") { $startInfo.ArgumentList.Add("--block128") }
        if ($mode -eq "wrapped") {
            $startInfo.ArgumentList.Add("--wrapped")
            $startInfo.ArgumentList.Add($wrapper)
            $startInfo.Environment["FL_WRAPPER_TRACE"] = "$prefix.trace.txt"
        } elseif ($mode -eq "engine") {
            $startInfo.Environment["FL_WRAPPER_TRACE"] = "$prefix.trace.txt"
        } else { $startInfo.Environment.Remove("FL_WRAPPER_TRACE") | Out-Null }
        $process = [System.Diagnostics.Process]::Start($startInfo)
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $timedOut = !$process.WaitForExit($TimeoutSeconds * 1000)
        if ($timedOut) { $process.Kill($true); $process.WaitForExit() }
        if ($timedOut -or $process.ExitCode -ne 0) { $failed = $true }
        [System.IO.File]::WriteAllText("$prefix.out.txt", $stdout.GetAwaiter().GetResult())
        [System.IO.File]::WriteAllText("$prefix.err.txt", $stderr.GetAwaiter().GetResult())
        $record = [ordered]@{
            timestamp = (Get-Date).ToString("o")
            plugin = $target
            mode = $mode
            run = $run
            timeout = $timedOut
            exit_code = $process.ExitCode
            note = "Separate process launches; OS cache state is uncontrolled. FL Studio is not involved."
        }
        $record | ConvertTo-Json | Set-Content -LiteralPath "$prefix.json" -Encoding utf8
        Write-Output "$Label run=$run mode=$mode timeout=$timedOut exit=$($process.ExitCode)"
        Get-Content -LiteralPath "$prefix.out.txt"
        Get-Content -LiteralPath "$prefix.err.txt"
        if (Test-Path -LiteralPath "$prefix.trace.txt") { Get-Content -LiteralPath "$prefix.trace.txt" }
        $process.Dispose()
    }
}
if ($failed) { throw "One or more measurements failed. See evidence for details." }

