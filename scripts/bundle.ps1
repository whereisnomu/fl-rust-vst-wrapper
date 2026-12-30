param([ValidateSet("debug","release")][string]$Profile = "release", [switch]$Effect, [switch]$DelayedFixture, [switch]$CaptureFixture, [switch]$LiveFixture)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "windows-names.ps1")
$root = Split-Path -Parent $PSScriptRoot
$artifacts = Join-Path $root "target/$Profile"
$dist = Join-Path $root "dist"
if (([int][bool]$Effect + [int][bool]$DelayedFixture + [int][bool]$CaptureFixture + [int][bool]$LiveFixture) -gt 1) { throw "Choose one bundle variant" }
$items = @()
if ($LiveFixture) {
    Assert-WindowsFileName "fixture-live"
    $dist = Join-Path $root "target/fixture-live"
    $artifacts = Join-Path $root "target/fixture-live-build/$Profile"
    $items += ,@("fl_fixture", "FL Wrapper Test Effect")
} elseif ($CaptureFixture) {
    Assert-WindowsFileName "fixture-capture"
    $dist = Join-Path $root "target/fixture-capture"
    $items += ,@("fl_fixture", "FL Wrapper Test Effect")
} elseif ($DelayedFixture) {
    $items += ,@("fl_fixture", "FL Wrapper Test Delayed")
} elseif ($Effect) {
    $items += ,@("fl_wrapper", "FL Rust Wrapper Effect")
    $items += ,@("fl_fixture", "FL Wrapper Test Effect")
} else {
    $items += ,@("fl_wrapper", "FL Rust Wrapper")
    $items += ,@("fl_fixture", "FL Wrapper Test")
}
foreach ($item in $items) {
    Assert-WindowsFileName ($item[1] + ".vst3")
    $source = Join-Path $artifacts ($item[0] + ".dll")
    $worker = Join-Path $root "target/$Profile/fl-wrapper-worker.exe"
    if (!(Test-Path -LiteralPath $source) -or !(Test-Path -LiteralPath $worker)) { throw "Build $Profile first" }
    $binaryDir = Join-Path $dist ($item[1] + ".vst3/Contents/x86_64-win")
    New-Item -ItemType Directory -Force -Path $binaryDir | Out-Null
    Copy-Item -LiteralPath $source -Destination (Join-Path $binaryDir ($item[1] + ".vst3")) -Force
    Copy-Item -LiteralPath $worker -Destination $binaryDir -Force
    if ($item[0] -eq "fl_wrapper") {
        Assert-WindowsFileName "fl-wrapper-worker-x86.exe"
        $x86 = Join-Path $root "target/i686-pc-windows-msvc/$Profile/fl-wrapper-worker.exe"
        foreach ($dir in @($artifacts, $binaryDir)) {
            Copy-Item -LiteralPath $x86 -Destination (Join-Path $dir "fl-wrapper-worker-x86.exe") -Force
        }
    }
    $licenses = Join-Path $root "THIRD_PARTY_LICENSES.txt"
    if (Test-Path -LiteralPath $licenses) {
        $resources = Join-Path $dist ($item[1] + ".vst3/Contents/Resources")
        New-Item -ItemType Directory -Force -Path $resources | Out-Null
        Copy-Item -LiteralPath $licenses -Destination $resources -Force
    }
}
Write-Output "Bundles created under $dist"

