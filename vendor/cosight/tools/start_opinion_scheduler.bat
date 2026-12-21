@echo off
chcp 65001 >nul
cd /d "%~dp0.."

REM 智城通舆情定时监测
REM 用法:
REM   start_opinion_scheduler.bat              立即跑一轮
REM   start_opinion_scheduler.bat once         立即跑一轮
REM   start_opinion_scheduler.bat loop         常驻（读 .env 间隔/时点）
REM   start_opinion_scheduler.bat install-task 注册 Windows 计划任务（每 6 小时）

set MODE=%~1
if "%MODE%"=="" set MODE=once

if /I "%MODE%"=="once" (
  python tools\opinion_scheduler.py --once
  exit /b %ERRORLEVEL%
)

if /I "%MODE%"=="loop" (
  python tools\opinion_scheduler.py --loop
  exit /b %ERRORLEVEL%
)

if /I "%MODE%"=="install-task" (
  set TASK_NAME=ZhichengtongOpinionMonitor
  set PY=%CD%\tools\opinion_scheduler.py
  schtasks /Create /TN "%TASK_NAME%" /TR "python \"%PY%\" --once" /SC HOURLY /MO 6 /F
  if errorlevel 1 (
    echo 注册失败。请以管理员身份运行，或手动创建计划任务。
    exit /b 1
  )
  echo 已注册计划任务: %TASK_NAME% （每 6 小时执行一次 --once）
  echo 查看: schtasks /Query /TN %TASK_NAME% /V /FO LIST
  echo 删除: schtasks /Delete /TN %TASK_NAME% /F
  exit /b 0
)

echo Unknown mode: %MODE%
echo Usage: start_opinion_scheduler.bat [once^|loop^|install-task]
exit /b 1
