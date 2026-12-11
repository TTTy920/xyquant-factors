$ErrorActionPreference = 'Stop'
$skillDir = Split-Path -Parent $PSScriptRoot
$wheel = Join-Path $skillDir 'assets/gildata_index_replication-0.1.0-py3-none-any.whl'
$entry = Join-Path $PSScriptRoot 'index_cli.py'
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw '此 Skill 需要 uv。请按 references/配置说明.md 准备运行环境。'
}
& uv run --no-project --python 3.13 --with $wheel python $entry @args
exit $LASTEXITCODE
