function Assert-WindowsFileName {
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Name)
    if (!$Name -or $Name -in @(".", "..")) { throw "Invalid filename component: '$Name'" }
    if ($Name -match '[<>:"/\\|?*\x00-\x1f]') { throw "Forbidden character in filename: '$Name'" }
    if ($Name -match '[ .]$') { throw "Filename ends in a space or period: '$Name'" }
    $stem = ($Name -split '\.', 2)[0].TrimEnd(' ')
    if ($stem -match '^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9\u00B9\u00B2\u00B3]|LPT[1-9\u00B9\u00B2\u00B3])$') {
        throw "Reserved Windows device name: '$Name'"
    }
    if ($Name.Length -gt 255) { throw "Filename exceeds 255 UTF-16 units" }
}
