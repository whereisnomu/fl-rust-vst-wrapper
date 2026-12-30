param(
    [Parameter(Mandatory)][ValidateSet('Start','Register','Restore','Watch')][string]$Action,
    [string]$Control,
    [string]$Backup,
    [int]$FlProcessId,
    [switch]$Pdc
)
$ErrorActionPreference = 'Stop'
$base = Join-Path $env:LOCALAPPDATA 'FLWrapperTest'
$key = 'HKCU:\Software\Image-Line\Shared\Paths'
$property = 'Shared data'
$root = Split-Path -Parent $PSScriptRoot
$names = @('FL Rust Wrapper.vst3','FL Rust Wrapper Effect.vst3','FL Wrapper Test.vst3','FL Wrapper Test Effect.vst3')
$vstRoot = Join-Path $env:LOCALAPPDATA 'Programs\Common\VST3'
function Get-BundleDigest([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File | Sort-Object FullName)
    if (!$files.Count) { throw "Empty bundle: $Path" }
    $lines = foreach ($file in $files) {
        $relative = $file.FullName.Substring($Path.Length)
        "$relative $((Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash)"
    }
    return ($lines -join "`n")
}
function Read-Control { Get-Content -LiteralPath (Join-Path $Control 'state.json') -Raw | ConvertFrom-Json }
function Write-Control($State) { $State | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $Control 'state.json') -Encoding utf8 }
function Restore-TestSession {
    $state = Read-Control
    if ($state.restored) { return }
    if ($state.pid) {
        $process = Get-Process -Id $state.pid -ErrorAction SilentlyContinue
        if ($process -and $process.StartTime.ToUniversalTime().Ticks.ToString() -eq $state.startTicks) {
            throw 'Test FL is still running. Close it before restoring.'
        }
    }
    $current = (Get-ItemProperty -LiteralPath $key -Name $property).$property
    if ($current -eq $state.testData) { Set-ItemProperty -LiteralPath $key -Name $property -Value $state.originalData }
    elseif ($current -ne $state.originalData) { throw 'Shared data changed independently. No registry value was overwritten.' }
    $archive = Join-Path $Control 'test-bundles'
    [IO.Directory]::CreateDirectory($archive) | Out-Null
    foreach ($bundle in $state.bundles) {
        $source = Join-Path $vstRoot $bundle.name
        $destination = Join-Path $archive $bundle.name
        if (!(Test-Path -LiteralPath $source)) { continue }
        if (Test-Path -LiteralPath $destination) { throw "Archive already exists: $destination" }
        if ((Get-BundleDigest $source) -ne $bundle.digest) { throw "Bundle changed independently: $source" }
        Move-Item -LiteralPath $source -Destination $destination
    }
    if ($state.captureControl -and (Test-Path -LiteralPath $state.captureControl)) {
        if ([IO.File]::ReadAllText($state.captureControl) -ne $state.capturePath) {
            throw 'Capture control changed independently. It was not removed.'
        }
        Remove-Item -LiteralPath $state.captureControl
    }
    $state.restored = $true
    Write-Control $state
}
if ($Action -eq 'Start') {
    if (Get-Process FL64,FL -ErrorAction SilentlyContinue) { throw 'Close FL Studio before starting a test session.' }
    $complete = Get-Content -LiteralPath (Join-Path $Backup 'complete.json') -Raw | ConvertFrom-Json
    if (!$complete.files -or !$complete.verified) { throw 'A completed backup is required.' }
    $captureControl = ''
    $capturePath = ''
    if ($Pdc) {
        $names += 'FL Wrapper Test Delayed.vst3'
        $captureControl = Join-Path $base 'pdc-capture.txt'
        if (Test-Path -LiteralPath $captureControl) { throw 'Capture control already exists.' }
    }
    # Never archive an existing matching user installation during Restore.
    foreach ($installed in @('FL Rust Wrapper.vst3','FL Rust Wrapper Effect.vst3')) {
        $live = Join-Path $vstRoot $installed
        if ((Test-Path -LiteralPath $live) -and
            (Get-BundleDigest $live) -eq (Get-BundleDigest (Join-Path $root "dist/$installed"))) {
            $names = @($names | Where-Object { $_ -ne $installed })
        }
    }
    foreach ($name in $names) {
        if (Test-Path -LiteralPath (Join-Path $vstRoot $name)) { throw "Existing bundle: $name" }
    }
    $id = [Guid]::NewGuid().ToString('N')
    $Control = Join-Path $base "controls\$id"
    if ($Pdc) { $capturePath = Join-Path $Control 'pdc-capture.wav' }
    $session = Join-Path $base "sessions\$id"
    [IO.Directory]::CreateDirectory($Control) | Out-Null
    [IO.Directory]::CreateDirectory($session) | Out-Null
    $oldData = (Get-ItemProperty -LiteralPath $key -Name $property).$property
    $testData = Join-Path $session 'userdata'
    $sourceData = Join-Path $base 'sessions\session-20261229\userdata'
    Copy-Item -LiteralPath $sourceData -Destination $testData -Recurse
    [IO.Directory]::CreateDirectory($vstRoot) | Out-Null
    $bundles = foreach ($name in $names) {
        $source = Join-Path $root "dist\$name"
        if ($Pdc -and $name -eq 'FL Wrapper Test Effect.vst3') {
            $source = Join-Path $root "target\fixture-live\$name"
        }
        @{ name = $name; source = $source; digest = Get-BundleDigest $source }
    }
    $state = @{ originalData = $oldData; testData = $testData; bundles = @($bundles); restored = $false; pid = 0; startTicks = ''; captureControl = $captureControl; capturePath = $capturePath; created = [DateTime]::UtcNow.ToString('o') }
    Write-Control $state
    try {
        $info = [Diagnostics.ProcessStartInfo]::new()
        $info.FileName = (Get-Command pwsh).Source
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        foreach ($arg in @('-NoProfile','-NonInteractive','-File',$PSCommandPath,'-Action','Watch','-Control',$Control)) { $info.ArgumentList.Add($arg) }
        [Diagnostics.Process]::Start($info) | Out-Null
        if ($Pdc) {
            $stream = [IO.File]::Open($captureControl, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
            try {
                $bytes = [Text.Encoding]::UTF8.GetBytes($capturePath)
                $stream.Write($bytes, 0, $bytes.Length)
            } finally { $stream.Dispose() }
        }
        foreach ($bundle in $bundles) { Copy-Item -LiteralPath $bundle.source -Destination $vstRoot -Recurse }
        Set-ItemProperty -LiteralPath $key -Name $property -Value $testData
    } catch { Restore-TestSession; throw }
    Write-Output $Control
} elseif ($Action -eq 'Register') {
    $state = Read-Control
    $process = Get-Process -Id $FlProcessId
    if ($process.ProcessName -ne 'FL64' -or $process.StartTime.ToUniversalTime() -lt ([DateTime]$state.created).ToUniversalTime()) { throw 'Unexpected FL process.' }
    $state.pid = $process.Id
    $state.startTicks = $process.StartTime.ToUniversalTime().Ticks.ToString()
    Write-Control $state
} elseif ($Action -eq 'Restore') {
    Restore-TestSession
} else {
    Start-Sleep -Seconds 720
    $state = Read-Control
    if (!$state.restored) {
        if ($state.pid) {
            $process = Get-Process -Id $state.pid -ErrorAction SilentlyContinue
            if ($process -and $process.StartTime.ToUniversalTime().Ticks.ToString() -eq $state.startTicks) { $process.Kill(); $process.WaitForExit() }
        }
        Restore-TestSession
    }
}
