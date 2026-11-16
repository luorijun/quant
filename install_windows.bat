@echo off
REM ==========================================
REM  防守型量化选股 · Windows 一键安装
REM  默认装到 D:\ai\.venv-picker（不往 C 盘塞任何东西）
REM ==========================================
setlocal

set "ROOT=%~dp0"
set "VENV=D:\ai\.venv-picker"
set "PIPCACHE=D:\ai\pip-cache"

echo [1/4] 检查 Python...
py -3 --version >nul 2>&1
if errorlevel 1 (
    echo     未找到 Python 3，请先安装 https://www.python.org/downloads/
    exit /b 1
)

echo [2/4] 创建虚拟环境 %VENV% ...
if not exist "%VENV%\Scripts\python.exe" (
    py -3 -m venv "%VENV%"
    if errorlevel 1 (
        echo     虚拟环境创建失败
        exit /b 1
    )
)

echo [3/4] 安装依赖（下载体积较大，耐心等待）...
if not exist "%PIPCACHE%" mkdir "%PIPCACHE%" >nul 2>&1
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip --cache-dir "%PIPCACHE%" >nul
"%VENV%\Scripts\python.exe" -m pip install --cache-dir "%PIPCACHE%" -r "%ROOT%requirements.txt"
if errorlevel 1 (
    echo     依赖安装失败，请检查网络
    echo     国内网络慢可改用镜像：pip install -i https://pypi.tuna.tsinghua.edu.cn/simple ...
    exit /b 1
)

echo [4/4] 安装本包...
"%VENV%\Scripts\python.exe" -m pip install --no-build-isolation --cache-dir "%PIPCACHE%" "%ROOT%"

if not exist "%ROOT%.env" (
    copy "%ROOT%.env.example" "%ROOT%.env" >nul
    echo     已生成 .env，请填入 MINIMAX_API_KEY 与 TUSHARE_TOKEN
)

echo.
echo 安装完成。使用：
echo   "%VENV%\Scripts\quant-picker.exe" llm-check              测试 LLM 连通性
echo   "%VENV%\Scripts\quant-picker.exe" live-check            实盘数据链路体检
echo   "%VENV%\Scripts\quant-picker.exe" screen --top 10       跑完整选股流程
echo   "%VENV%\Scripts\quant-picker.exe" web                   启动本地 Web 看板
echo   "%VENV%\Scripts\quant-picker.exe" mcp                   启动 MCP 服务器
endlocal
