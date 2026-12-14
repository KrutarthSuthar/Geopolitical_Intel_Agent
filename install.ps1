$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Project
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python not found. Install Python 3.12+ and enable Add python.exe to PATH."
}
if (-not (Test-Path ".venv")) { python -m venv .venv }
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt
New-Item -ItemType Directory -Force -Path "data","logs","output" | Out-Null
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    ollama pull qwen3.5:4b
} else {
    Write-Warning "Install Ollama for Windows, reopen PowerShell, then run: ollama pull qwen3.5:4b"
}
Write-Host "Edit .env, then run: .\.venv\Scripts\python.exe main.py --edition morning --dry-run"
