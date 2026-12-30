param([string]$Compiler="makensis.exe")
$ErrorActionPreference="Stop"
Push-Location $PSScriptRoot
try {
    $files = Get-ChildItem out/backend -Recurse -Force
    if (!$files -or ($files | Where-Object Name -Match '^(\.archcode|config\.yaml|sessions|debug\.log|\.env)$')) {throw "Unexpected backend payload"}
    $lines = @($files | Sort-Object FullName -Descending | ForEach-Object {
        $rel = $_.FullName.Substring("$PSScriptRoot\out\".Length)
        $op = if ($_.PSIsContainer) {"RMDir"} else {"Delete"}
        $op + ' "$INSTDIR\' + $rel + '"'
    }) + @('RMDir "$INSTDIR\backend"')
    [System.IO.File]::WriteAllLines("$PSScriptRoot\out\remove.nsh", [string[]]$lines, (New-Object System.Text.UTF8Encoding($true)))
    & $Compiler /V2 setup.nsi
    if ($LASTEXITCODE) { throw "NSIS failed" }
    $file = Get-Item out/ArchCode-0.3.5-windows-x64-setup.exe
    (Get-FileHash $file).Hash + "  " + $file.Name | Set-Content out/SHA256SUMS.txt -Encoding ascii
    @{version="0.3.5";platform="windows-x64";sha256=(Get-FileHash $file).Hash;size=$file.Length;commit=(git rev-parse HEAD)} | ConvertTo-Json | Set-Content out/build-info.json -Encoding utf8
    $file | Select-Object FullName,Length
} finally { Pop-Location }
