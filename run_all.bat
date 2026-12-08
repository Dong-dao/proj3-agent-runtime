@echo off
rem 一键复现脚本（Windows，T2 陈苗苗）—— 契约② 命令链，Python 3.11 专用，对应 run_all.sh
rem 用法：直接运行；若 3.11 不在 PATH，先设置 PY311=C:\path\to\python3.11.exe
cd /d %~dp0

rem --- 锁定 Python 3.11：优先 PY311 环境变量，其次 py -3.11，最后 python（须为 3.11.x）---
set "PY=%PY311%"
if not defined PY (
  py -3.11 -c "import sys;sys.exit(0)" >nul 2>&1 && set "PY=py -3.11"
)
if not defined PY set "PY=python"
%PY% -c "import sys;print('使用解释器:',sys.version)"
%PY% -c "import sys;sys.exit(0 if sys.version_info[:2]==(3,11) else 1)"
if errorlevel 1 (
  echo 错误：本脚本要求 Python 3.11.x（技术栈锁定）。请安装 3.11 或设置 PY311 指向 3.11 解释器。
  exit /b 1
)

echo == [1/6] 建虚拟环境（Python 3.11）==
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import sys;sys.exit(0 if sys.version_info[:2]==(3,11) else 1)" >nul 2>&1
  if errorlevel 1 rmdir /s /q .venv
)
%PY% -m venv .venv
if errorlevel 1 exit /b 1
call .venv\Scripts\activate.bat

echo == [2/6] 安装锁定依赖（requirements.lock，3.11 兼容版本）==
python -m pip install -q -r requirements.lock
if errorlevel 1 exit /b 1

echo == [3/6] 全量单测（79 例 S1/S2 回归 + S3 专项）==
python -m pytest -q tests/
if errorlevel 1 exit /b 1

echo == [4/6] 三基线实验（serial,naive,runtime x repeat 3）==
for /f "tokens=2-4 delims=/ " %%a in ('date /t') do set STAMP=%%c%%a%%b
for /f "tokens=1-3 delims=: " %%a in ('time /t') do set CLOCK=%%a%%b%%c
set RESULT=results\s3-%STAMP%-%CLOCK%.json
python bench\bench.py --baseline serial,naive,runtime --repeat 3 --out "%RESULT%"
if errorlevel 1 exit /b 1

echo == [5/6] JSON 合法性校验 ==
python -m json.tool "%RESULT%" > nul && echo JSON 合法：%RESULT%
if errorlevel 1 exit /b 1

echo == [6/6] 三基线绘图（--in/--out，图例 naive (FIFO)）==
python bench\plot.py --in "%RESULT%" --out figures\
if errorlevel 1 exit /b 1

echo 一键复现完成：%RESULT%
