param()

$root = Split-Path -Parent $PSScriptRoot
$env:CARGO_HOME = Join-Path $root '.tools\cargo'
$env:RUSTUP_HOME = Join-Path $root '.tools\rustup'
$env:TMP = Join-Path $root '.tools\tmp'
$env:TEMP = $env:TMP
New-Item -ItemType Directory -Force -Path $env:TMP | Out-Null
$env:PATH = "$env:CARGO_HOME\bin;$env:PATH"
$cargo = Join-Path $env:CARGO_HOME 'bin\cargo.exe'
if (-not (Test-Path -LiteralPath $cargo)) {
    throw "Rust 工具链未安装到 $cargo。请先按 docs/RUST_ARCHITECTURE.md 安装。"
}
Push-Location $root
try {
    & $cargo @args
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
