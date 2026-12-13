@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts" set "PATH=%~dp0.venv\Scripts;%PATH%"
title 签到领福利 · 桌面版打包

echo ============================================
echo   签到控制台 · Windows 桌面版一键打包
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.9+ 并勾选 Add to PATH
    pause
    exit /b 1
)

echo [1/3] 检查打包依赖 pywebview + pyinstaller ...
python -c "import webview, PyInstaller" >nul 2>nul
if not errorlevel 1 (
    echo   依赖已安装，跳过。
    goto BUILD
)

echo   正在安装（用默认 PyPI 源，清华源可能缺 pywebview）...
python -m pip install --upgrade pywebview pyinstaller
if errorlevel 1 (
    echo   默认源失败，尝试清华源 ...
    python -m pip install --upgrade pywebview pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
)
python -c "import webview, PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络后重试
    pause
    exit /b 1
)

:BUILD
echo.
echo [2/3] 开始打包（首次约 2-5 分钟，请耐心等待）...
rem Build from the spec: it is the single source of truth for packaging.
rem Building from script args would regenerate the spec and drop hand-edited config.
python -m PyInstaller --noconfirm --clean 签到领福利.spec
if errorlevel 1 (
    echo [错误] 打包失败，请把上方报错信息发给助手
    pause
    exit /b 1
)

echo.
echo [3/3] 打包完成！
echo.
echo   exe 位置: %~dp0dist\签到领福利.exe
echo.
echo   ★ 使用方法：把 dist\签到领福利.exe 复制到项目根目录
echo     （与 cmcc_sign.py、dashboard.py 同一层级），双击运行即可。
echo   ★ 注意：界面内点按钮由本 exe 自带运行时执行（--run-script），无需装 Python；
echo     仅通过 Windows 计划任务（run_*.bat）或 run_gui.bat 定时运行时才需系统 Python。
echo.
pause
