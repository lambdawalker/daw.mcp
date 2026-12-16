@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

where.exe uv >nul 2>&1
if errorlevel 1 (
    echo Install uv and add it to PATH before starting the server. 1>&2
    goto :failed
)
if not exist "config.yaml" (
    echo Run run-admin.bat to whitelist an instrument or configure config.yaml manually. 1>&2
    goto :failed
)
if not defined DAW_API_TOKEN (
    echo Set DAW_API_TOKEN before starting the server. See README.md. 1>&2
    goto :failed
)

uv run --locked --no-dev uvicorn server:app --host 127.0.0.1 --port 8765 %* --workers 1 --no-proxy-headers --limit-concurrency 16
set "status=%errorlevel%"
popd
exit /b %status%

:failed
popd
exit /b 1
