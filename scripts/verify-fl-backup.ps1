param(
    [Parameter(Mandatory = $true)][string]$Backup,
    [string]$Source = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Image-Line'),
    [switch]$Details
)

$ErrorActionPreference = 'Stop'
if (Get-Process -Name 'FL64','FL' -ErrorAction SilentlyContinue) { throw 'Close FL Studio before verifying user data.' }
$sourceRoot = [IO.Path]::GetFullPath($Source).TrimEnd('\') + '\'
$manifest = Join-Path $Backup 'manifest.jsonl'
$complete = Get-Content -LiteralPath (Join-Path $Backup 'complete.json') -Raw | ConvertFrom-Json
if (!$complete.verified) { throw 'Backup has no successful verification marker.' }
$sha = [Security.Cryptography.SHA256]::Create()
$known = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
$checked = 0; $missing = 0; $changed = 0; $added = 0
try {
    foreach ($line in [IO.File]::ReadLines($manifest)) {
        $entry = $line | ConvertFrom-Json
        $path = [IO.Path]::GetFullPath((Join-Path $sourceRoot $entry.path))
        if (!$path.StartsWith($sourceRoot, [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid manifest path.' }
        $null = $known.Add($path)
        if (![IO.File]::Exists($path)) {
            $missing++
            if ($Details) { Write-Output "Missing: $($entry.path)" }
            continue
        }
        $info = [IO.FileInfo]::new($path)
        if ($info.Length -ne $entry.bytes) {
            $changed++
            if ($Details) { Write-Output "Changed: $($entry.path)" }
            continue
        }
        $stream = [IO.File]::OpenRead($path)
        try { $digest = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
        finally { $stream.Dispose() }
        if ($digest -ne $entry.sha256) {
            $changed++
            if ($Details) { Write-Output "Changed: $($entry.path)" }
        }
        $checked++
    }
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($sourceRoot)
    while ($pending.Count) {
        foreach ($path in [IO.Directory]::EnumerateFileSystemEntries($pending.Pop())) {
            $attributes = [IO.File]::GetAttributes($path)
            if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'A reparse point was found.' }
            if ($attributes -band [IO.FileAttributes]::Directory) { $pending.Push($path) }
            elseif (!$known.Contains($path)) {
                $added++
                if ($Details) { Write-Output "Added: $($path.Substring($sourceRoot.Length))" }
            }
        }
    }
} finally { $sha.Dispose() }
$result = [pscustomobject]@{ ManifestFiles = $known.Count; Hashed = $checked; Missing = $missing; Changed = $changed; Added = $added }
$result
if ($known.Count -ne $complete.files -or $missing -or $changed -or $added) { exit 1 }
