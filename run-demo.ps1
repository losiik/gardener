param([int] $Port = 8000)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv/Scripts/python.exe"

if (-not (Test-Path "frontend/dist/index.html")) {
    throw "Сначала соберите админку: npm --prefix frontend ci; npm --prefix frontend run build"
}

$env:DATABASE_URL = "sqlite:///" + (Join-Path $PSScriptRoot "gardener-demo.db").Replace("\", "/")
$env:ADMIN_LOGIN = "demo"
$env:ADMIN_PASSWORD = "gardener-demo"
$env:SESSION_SECRET = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
$env:SECURE_COOKIES = "0"
$env:TELEGRAM_BOT_TOKEN = ""
$env:TELEGRAM_BOT_USERNAME = ""
$env:TELEGRAM_DISPATCHER_CHAT_ID = ""

& $python -m gardener.demo
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Демо: http://127.0.0.1:$Port   Логин: demo   Пароль: gardener-demo"
& $python -m uvicorn main:app --host 127.0.0.1 --port $Port
