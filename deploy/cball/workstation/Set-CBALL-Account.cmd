@echo off
setlocal EnableDelayedExpansion
set "CBALL_TARGET=cball-175"
if exist "%~dp0ssh-target.local" set /p "CBALL_TARGET="<"%~dp0ssh-target.local"
title CBALL Selfhost - Account setup
echo CBALL Selfhost - Set or replace the workstation administrator
echo Your password is entered only at the hidden remote prompt.
"%SystemRoot%\System32\OpenSSH\ssh.exe" -tt -o StrictHostKeyChecking=yes -o ClearAllForwardings=yes -o ForwardAgent=no -o ConnectTimeout=10 -- "!CBALL_TARGET!" "cd /data/infrastructure/selfhost && docker compose -f compose.json exec portal python -B /portal/set_account.py"
if errorlevel 1 (
  echo Setup failed. Check SSH and the selfhost portal.
  pause
  exit /b 1
)
echo Sign in at https://cball.computing.ncku.edu.tw/selfhost/
pause
