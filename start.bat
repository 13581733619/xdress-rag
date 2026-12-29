@echo off
setlocal
cd /d "%~dp0"

set "PY=%~dp0.conda\python.exe"
if not exist "%PY%" (
  echo [错误] 找不到便携 Python：%PY%
  pause
  exit /b 1
)

rem Self-heal portable launcher paths after copying/moving this folder
"%PY%" "%~dp0fix_portable_env.py"
set "PATH=%~dp0.conda\Scripts;%PATH%"

rem 从 .env（经 config.py）读取监听地址与端口，改配置无需改本脚本
for /f "delims=" %%A in ('"%PY%" -c "import config; print(config.WEB_HOST, config.WEB_PORT)" 2^>nul') do set "ADDR=%%A"
if not defined ADDR set "ADDR=127.0.0.1 9680"
for /f "tokens=1,2 delims= " %%H in ("%ADDR%") do (
  set "HOST=%%H"
  set "PORT=%%I"
)
set "URL=http://%HOST%:%PORT%"

echo ============================================
echo   XDress-RAG 知识图谱一键启动
echo   访问地址：%URL%
echo ============================================

rem 已在运行则不重复启动，直接打开浏览器
"%PY%" -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1], timeout=1)" "%URL%/api/status" >nul 2>&1
if not errorlevel 1 (
  echo 服务已在运行，直接打开浏览器...
  start "" "%URL%"
  exit /b 0
)

echo 正在启动 run_chat 服务...
echo 日志显示在新窗口，关闭该窗口即停止服务。
start "RAG 服务" /D "%~dp0" "%PY%" -u run_chat.py

echo 等待服务就绪...
set /a N=0
:wait
"%PY%" -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1], timeout=1)" "%URL%/api/status" >nul 2>&1
if not errorlevel 1 goto ready
set /a N+=1
if %N% GEQ 90 (
  echo [警告] 等待超时，服务可能启动失败，请查看服务窗口日志。
  pause
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto wait

:ready
echo 服务已就绪，正在打开浏览器：%URL%
start "" "%URL%"
exit /b 0
