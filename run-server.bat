@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

where.exe uv >nul 2>&1
if errorlevel 1 (
    echo Install uv and add it to PATH before starting the server. 1>&2
    goto :failed
)
uv run --locked --no-dev python -m daw.host.launcher --port 8765 %* --workers 1 --no-proxy-headers --limit-concurrency 16
set "status=%errorlevel%"
popd
exit /b %status%

:failed
popd
exit /b 1
