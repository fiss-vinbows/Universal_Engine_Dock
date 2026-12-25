@echo off
rem build.ps1 を実行する(ダブルクリック用)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1" %*
pause
