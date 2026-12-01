@echo off
setlocal EnableExtensions DisableDelayedExpansion
where py >nul 2>&1
if errorlevel 1 goto python_missing
py -3.12 -V >nul 2>&1
if errorlevel 1 goto python_missing
py -3.12 -I "%~dp0start_tickspan.py" %*
if not errorlevel 1 exit /b 0
echo.
pause
exit /b 1

:python_missing
echo Install Python 3.12 with the Python launcher, then open Start-Tickspan.cmd again.
pause
exit /b 1
