param([string]$Compiler="makensis.exe")
$ErrorActionPreference="Stop"
Push-Location $PSScriptRoot
try {
    $files = Get-ChildItem out/backend -Recurse -Force
    if (!$files -or ($files | Where-Object Name -Match '^(\.archcode|config\.yaml|sessions|debug\.log|\.env)$')) {throw "Unexpected backend payload"}
    $files | Sort-Object FullName -Descending | ForEach-Object {
        $rel = $_.FullName.Substring("$PSScriptRoot\out\".Length)
        $op = if ($_.PSIsContainer) {"RMDir"} else {"Delete"}
        $op + ' "$INSTDIR\' + $rel + '"'
    } | Set-Content out/remove.nsh -Encoding utf8BOM
    Add-Content out/remove.nsh 'RMDir "$INSTDIR\backend"'
    & $Compiler /V2 setup.nsi
    if ($LASTEXITCODE) { throw "NSIS failed" }
    $file = Get-Item out/ArchCode-0.3.1-windows-x64-setup.exe
    (Get-FileHash $file).Hash + "  " + $file.Name | Set-Content out/SHA256SUMS.txt -Encoding ascii
    @{version="0.3.1";platform="windows-x64";sha256=(Get-FileHash $file).Hash;size=$file.Length;commit=(git rev-parse HEAD)} | ConvertTo-Json | Set-Content out/build-info.json -Encoding utf8
    $file | Select-Object FullName,Length
} finally { Pop-Location }
