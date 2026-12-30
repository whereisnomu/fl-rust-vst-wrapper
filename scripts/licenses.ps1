param([string]$Cargo = "cargo")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$info = [System.Diagnostics.ProcessStartInfo]::new()
$info.FileName = $Cargo
$info.WorkingDirectory = $root
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.RedirectStandardOutput = $true
$info.RedirectStandardError = $true
foreach ($arg in @("metadata","--locked","--format-version","1","--filter-platform","x86_64-pc-windows-msvc")) {
    $info.ArgumentList.Add($arg)
}
$process = [System.Diagnostics.Process]::Start($info)
$stdout = $process.StandardOutput.ReadToEndAsync()
$stderr = $process.StandardError.ReadToEndAsync()
$process.WaitForExit()
if ($process.ExitCode -ne 0) { throw $stderr.GetAwaiter().GetResult() }
$metadata = $stdout.GetAwaiter().GetResult() | ConvertFrom-Json
$process.Dispose()
$ids = [System.Collections.Generic.HashSet[string]]::new()
foreach ($node in $metadata.resolve.nodes) { [void]$ids.Add($node.id) }
$lines = [System.Text.StringBuilder]::new()
[void]$lines.AppendLine("Third-party licenses for the Windows x86_64 build")
[void]$lines.AppendLine("Generated from Cargo.lock and cargo metadata. Review before redistribution.")
foreach ($package in ($metadata.packages | Where-Object { $_.source -and $ids.Contains($_.id) } | Sort-Object name,version)) {
    [void]$lines.AppendLine()
    [void]$lines.AppendLine(("===== {0} {1} =====" -f $package.name,$package.version))
    [void]$lines.AppendLine(("License expression: {0}" -f $package.license))
    [void]$lines.AppendLine(("Source: {0}" -f $package.source))
    $directory = Split-Path -Parent $package.manifest_path
    $files = @(Get-ChildItem -LiteralPath $directory -File | Where-Object Name -Match '^(license|copying|notice)' | Sort-Object Name)
    if (!$files.Count -and $package.source.StartsWith("git+")) {
        $parent = Split-Path -Parent $directory
        $files = @(Get-ChildItem -LiteralPath $parent -File | Where-Object Name -Match '^(license|copying|notice)' | Sort-Object Name)
    }
    if (!$files.Count -and $package.name -eq "com-scrape-types") {
        # The published crate declares Apache-2.0 OR MIT but omits license files.
        $files = @(Get-Item -LiteralPath (Join-Path $root "licenses/com-scrape-types-LICENSE-APACHE"))
    }
    if (!$files.Count) { Write-Warning ("No license file found for " + $package.name) }
    foreach ($file in $files) {
        [void]$lines.AppendLine(("--- " + $file.Name + " ---"))
        [void]$lines.AppendLine([System.IO.File]::ReadAllText($file.FullName))
    }
}
# The Windows editor compatibility patch replaces this dependency with a local
# source copy, so Cargo reports no registry or Git source for it.
$vendor = Join-Path $root "vendor/vst-audio-worker-sys"
[void]$lines.AppendLine()
[void]$lines.AppendLine("===== vst-audio-worker-sys 0.14.0 (locally modified) =====")
[void]$lines.AppendLine("Source: 115dkk/vst-audio at 126cee594d2ace9378408e67b0813e32a42237b3")
[void]$lines.AppendLine([System.IO.File]::ReadAllText((Join-Path $vendor "PATCHES.md")))
foreach ($file in (Get-ChildItem -LiteralPath $vendor -File | Where-Object Name -Match '^(license|copying|notice)' | Sort-Object Name)) {
    [void]$lines.AppendLine(("--- " + $file.Name + " ---"))
    [void]$lines.AppendLine([System.IO.File]::ReadAllText($file.FullName))
}
[System.IO.File]::WriteAllText((Join-Path $root "THIRD_PARTY_LICENSES.txt"), $lines.ToString())
