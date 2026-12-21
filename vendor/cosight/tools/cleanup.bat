@echo off
cd /d "%~dp0.."
python tools/cleanup_workspace.py %*
