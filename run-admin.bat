@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
where.exe uv >nul 2>&1
if errorlevel 1 (
    echo Install uv and add it to PATH before starting the dashboard. 1>&2
    popd
    exit /b 1
)
uv run --locked --no-dev admin.py %*
set "status=%errorlevel%"
popd
exit /b %status%
