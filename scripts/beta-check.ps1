param([ValidateRange(1,100)][int]$Rounds = 1, [string]$Report = "target/beta-check.xml", [switch]$Editor)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot/windows-names.ps1"
Assert-WindowsFileName ([IO.Path]::GetFileName($Report))
$file = [IO.Path]::GetFullPath($Report, $root)
$stream = [IO.File]::Open($file, [IO.FileMode]::CreateNew)
$xml = [Xml.XmlWriter]::Create($stream)
$xml.WriteStartElement("beta")
$xml.WriteAttributeString("utc", [DateTime]::UtcNow.ToString("o"))
$xml.WriteAttributeString("setup", (Get-FileHash "$root/releases/FL-Rust-Wrapper-Setup.exe").Hash)
$xml.WriteAttributeString("editor", $Editor.IsPresent.ToString().ToLowerInvariant())
try {
    for ($i=1; $i -le $Rounds; $i++) {
        $seen = @{}
        & "$PSScriptRoot/test.ps1" -Editor:$Editor | ForEach-Object {
            if ($_ -match '^case=([a-z0-9-]+) timeout=False exit=0$') {
                $name = $Matches[1]
                $seen[$name] = $true
                $xml.WriteStartElement("passed")
                $xml.WriteAttributeString("round", "$i")
                $xml.WriteAttributeString("case", $name)
                $xml.WriteEndElement()
                Write-Output "$i $name"
            }
        }
        foreach ($name in 'wrapped-crash','wrapped-hang','shutdown-hang','wrapped-reopen','headless-analysis') {
            if (!$seen.ContainsKey($name)) { throw "Missing scenario $name" }
        }
        if ($seen.Count -lt 19) { throw "Incomplete fixture suite" }
        if ($Editor) {
            foreach ($name in 'packaged-editor','catalog-editor','packaged-editor-latency','packaged-editor-delayed-fixture','embedded-worker-editor','compact-editor-capture') {
                if (!$seen.ContainsKey($name)) { throw "Missing editor scenario $name" }
            }
        }
    }
    $xml.WriteElementString("result","passed")
} finally {
    $xml.Dispose()
    $stream.Dispose()
}
