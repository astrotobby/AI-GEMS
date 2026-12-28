$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = Join-Path $Root "src"
$env:LOCAL_LLM_HOST = "127.0.0.1"
$env:LOCAL_LLM_PORT = "9940"
$env:LOCAL_LLM_UPSTREAM = "http://127.0.0.1:9932"
$env:PYTHONUNBUFFERED = "1"

Write-Host "Starting Chanzera.ai gateway on http://127.0.0.1:9940"
Write-Host "Requires the local Qwen API at 127.0.0.1:9932 and OpenCode at 127.0.0.1:28894."
python -m guardrail_lab.local_api
