@echo off
rem 一键复现脚本（Windows，T2 陈苗苗）—— S3 契约② 命令链，对应 run_all.sh
cd /d %~dp0

echo == [1/6] 建虚拟环境 ==
python -m venv .venv
call .venv\Scripts\activate.bat

echo == [2/6] 安装锁定依赖（requirements.lock）==
pip install -q -r requirements.lock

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
