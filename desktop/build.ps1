param([string]$Compiler="makensis.exe")
$ErrorActionPreference="Stop"
Push-Location "$PSScriptRoot/.."
try {
    npm.cmd --prefix web ci
    if ($LASTEXITCODE) { throw "npm ci failed" }
    npm.cmd --prefix web run build
    if ($LASTEXITCODE) { throw "Frontend build failed" }
    cargo build --locked --release --manifest-path desktop/Cargo.toml
    if ($LASTEXITCODE) { throw "Rust build failed" }
    uv sync --frozen
    if ($LASTEXITCODE) { throw "uv sync failed" }
    uv pip install pyinstaller==6.22.3
    if ($LASTEXITCODE) { throw "PyInstaller install failed" }
New-Item -Force -ItemType Directory desktop/out | Out-Null
$env:PYINSTALLER_CONFIG_DIR="$PWD/desktop/out/cache"
$pyiArgs = @(
        '-m','PyInstaller','--noconfirm','--paths','.','--distpath','desktop/out',
        '--workpath','desktop/out/build','--specpath','desktop/out',
        '--add-data',"`"$PWD/web/dist;web/dist`"",
        '--add-data',"`"$PWD/archcode/agents/builtins;archcode/agents/builtins`"",
        '--exclude-module','pytest','desktop/backend.py'
    )
    $proc = Start-Process -FilePath ".venv/Scripts/python" -ArgumentList $pyiArgs -WorkingDirectory $PWD -NoNewWindow -Wait -PassThru -RedirectStandardOutput "desktop/out/pack.stdout.log" -RedirectStandardError "desktop/out/pack.log"
    if ($proc.ExitCode) { Get-Content desktop/out/pack.log -Tail 40; throw "Backend build failed" }
    .venv/Scripts/python desktop/smoke.py
    if ($LASTEXITCODE) { throw "Backend verification failed" }
    & ./desktop/bundle.ps1 -Compiler $Compiler
} finally { Pop-Location }
