$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'windows-names.ps1')
$root = Split-Path -Parent $PSScriptRoot
$name = 'agent-wrapper-' + [Guid]::NewGuid().ToString('N') + '.txt'
Assert-WindowsFileName $name
$trace = Join-Path (Join-Path $root 'target') $name
$reservation = [IO.File]::Open($trace, [IO.FileMode]::CreateNew)
$reservation.Dispose()

function Invoke-HiddenTestProcess {
    param([string]$Executable, [string[]]$Arguments, [hashtable]$Environment = @{}, [int]$Timeout = 30000)
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $Executable
    $start.WorkingDirectory = $root
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    foreach ($argument in $Arguments) { $start.ArgumentList.Add($argument) }
    foreach ($key in @('FL_WRAPPER_PLUGIN','FL_WRAPPER_CLASS_ID','FL_WRAPPER_WORKER','FL_FIXTURE_FAULT','FL_FIXTURE_LATENCY')) {
        $start.Environment.Remove($key) | Out-Null
    }
    foreach ($key in $Environment.Keys) { $start.Environment[$key] = $Environment[$key] }
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit($Timeout)) {
            $process.Kill($true)
            $process.WaitForExit()
            throw "Timed out: $Executable"
        }
        $out = $stdout.GetAwaiter().GetResult()
        $err = $stderr.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) { throw "Exit $($process.ExitCode): $err $out" }
        return $out
    } finally { $process.Dispose() }
}

try {
    $fixture = (Resolve-Path -LiteralPath (Join-Path $root 'dist/FL Wrapper Test.vst3')).Path
    $lifecycle = (Resolve-Path -LiteralPath (Join-Path $root 'target/release/fl-lifecycle.exe')).Path
    $client = (Resolve-Path -LiteralPath (Join-Path $root 'target/fl-agent-client/debug/fl-agent-client.exe')).Path
    $python = (Get-Command python.exe).Source
    $server = (Resolve-Path -LiteralPath (Join-Path $root 'scripts/wrapper_analysis_mcp.py')).Path
    $null = Invoke-HiddenTestProcess $lifecycle @($fixture, '--headless-analysis-test') @{
        FL_WRAPPER_TRACE = $trace
        FL_WRAPPER_HEADLESS_ANALYSIS = '1'
    }
    $lines = [IO.File]::ReadAllText($trace)
    $matches = [regex]::Matches($lines, 'pid=(\d+) trace=\d+ elapsed_ms=[\d.]+ analysis_v1 module=host enabled=true frames=(\d+)')
    if (!$matches.Count) { throw 'No analysis record in fixture trace' }
    $pidValue = $matches[$matches.Count - 1].Groups[1].Value
    $response = Invoke-HiddenTestProcess $client @('wrapper-analysis', $pidValue, '--', $python, $server, '--trace', $trace)
    $result = $response | ConvertFrom-Json
    if ($result.isError) { throw 'MCP tool reported an error' }
    $xml = [xml]$result.content[0].text
    $record = $xml.'wrapper-analysis'.instance
    if (!$record -or $record.pid -ne $pidValue -or [long]$record.frames -le 0 -or [double]$record.peak_l -le 0) {
        throw 'Invalid analysis record'
    }
    Write-Output "wrapper MCP passed pid=$pidValue frames=$($record.frames) peak_l=$($record.peak_l)"
} finally {
    [IO.File]::Delete($trace)
}
