param(
    [string]$BackupRoot = (Join-Path $env:LOCALAPPDATA 'FLWrapperTest\backups')
)

$ErrorActionPreference = 'Stop'
$source = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Image-Line'
if (!(Test-Path -LiteralPath $source -PathType Container)) { throw 'Image-Line user data folder not found.' }
if (Get-Process -Name 'FL64','FL' -ErrorAction SilentlyContinue) { throw 'Close FL Studio before making a consistent backup.' }
$source = [IO.Path]::GetFullPath($source).TrimEnd('\')
$root = [IO.Path]::GetFullPath($BackupRoot).TrimEnd('\')
if ($root.Equals($source, [StringComparison]::OrdinalIgnoreCase) -or $root.StartsWith($source + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Backup must be outside the source folder.' }

$entries = [Collections.Generic.List[object]]::new()
$pending = [Collections.Generic.Stack[string]]::new()
$pending.Push($source)
while ($pending.Count) {
    $directory = $pending.Pop()
    foreach ($path in [IO.Directory]::EnumerateFileSystemEntries($directory)) {
        $attributes = [IO.File]::GetAttributes($path)
        if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'A reparse point was found. Backup stopped before copying.' }
        $relative = $path.Substring($source.Length + 1)
        if ($attributes -band [IO.FileAttributes]::Directory) {
            $entries.Add(@{ Relative = $relative; Directory = $true })
            $pending.Push($path)
        } else {
            $entries.Add(@{ Relative = $relative; Directory = $false })
        }
    }
}
$destination = Join-Path $root ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8))
$copy = Join-Path $destination 'Image-Line'
[IO.Directory]::CreateDirectory($copy) | Out-Null
$manifest = [IO.StreamWriter]::new((Join-Path $destination 'manifest.jsonl'), $false, [Text.UTF8Encoding]::new($false))
$sha = [Security.Cryptography.SHA256]::Create()
function Get-FileDigest([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
    finally { $stream.Dispose() }
}
$count = 0
[long]$bytes = 0
try {
    foreach ($entry in $entries) {
        $from = Join-Path $source $entry.Relative
        $to = Join-Path $copy $entry.Relative
        if ($entry.Directory) { [IO.Directory]::CreateDirectory($to) | Out-Null; continue }
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to)) | Out-Null
        $before = [IO.FileInfo]::new($from)
        $length = $before.Length
        $modified = $before.LastWriteTimeUtc
        [IO.File]::Copy($from, $to, $false)
        $sourceHash = Get-FileDigest $from
        $copyHash = Get-FileDigest $to
        $after = [IO.FileInfo]::new($from)
        if ($sourceHash -ne $copyHash -or $after.Length -ne $length -or $after.LastWriteTimeUtc -ne $modified) { throw 'A source file changed or a copy failed verification.' }
        $manifest.WriteLine((@{ path = $entry.Relative; bytes = $length; sha256 = $copyHash } | ConvertTo-Json -Compress))
        $count++
        $bytes += $length
    }
} finally { $manifest.Dispose(); $sha.Dispose() }

foreach ($key in @('FL Studio 26', 'FL Plugin Scanner')) {
    $registryPath = 'HKCU\Software\Image-Line\' + $key
    if (!(Test-Path -LiteralPath ('Registry::HKEY_CURRENT_USER\Software\Image-Line\' + $key))) { continue }
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = Join-Path $env:SystemRoot 'System32\reg.exe'
    $info.Arguments = 'export "' + $registryPath + '" "' + (Join-Path $destination ($key + '.reg')) + '" /y'
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = [Diagnostics.Process]::Start($info)
    try {
        $out = $process.StandardOutput.ReadToEndAsync()
        $err = $process.StandardError.ReadToEndAsync()
        $process.WaitForExit()
        $null = $out.Result
        $null = $err.Result
        if ($process.ExitCode -ne 0) { throw 'Registry settings export failed.' }
    } finally { $process.Dispose() }
}
@{ files = $count; bytes = $bytes; verified = $true; utc = [DateTime]::UtcNow.ToString('o') } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $destination 'complete.json') -Encoding UTF8
[pscustomobject]@{ Backup = $destination; Files = $count; Bytes = $bytes; Verified = $true }
