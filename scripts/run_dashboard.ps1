# Opens the dashboard in your browser. Stop it with Ctrl+C in this window.
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Streamlit = Join-Path $Repo ".venv\Scripts\streamlit.exe"
if (-not (Test-Path $Streamlit)) { throw "Streamlit not installed. Run: pip install -e `".[app]`"" }
Set-Location $Repo
& $Streamlit run (Join-Path $Repo "app\streamlit_app.py")
