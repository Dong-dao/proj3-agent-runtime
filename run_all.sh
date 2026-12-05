#!/usr/bin/env bash
# 一键复现脚本（T2 陈苗苗）—— S3 契约② 命令链
# 用法：bash run_all.sh   （openEuler / Linux 与 Windows Git Bash 均可）
# 步骤：建 venv -> 装锁依赖 -> 全量单测 -> 三基线实验(serial,naive,runtime)
#       -> json.tool 校验 -> plot.py 绘图（--in/--out）
# 原始 JSON 只追加不覆盖：每次运行单独生成时间戳文件。
set -e
cd "$(dirname "$0")"

echo "== [1/6] 建虚拟环境 =="
python -m venv .venv
if [ -f .venv/bin/activate ]; then source .venv/bin/activate; else source .venv/Scripts/activate; fi

echo "== [2/6] 安装锁定依赖（requirements.lock）=="
pip install -q -r requirements.lock

echo "== [3/6] 全量单测（79 例 S1/S2 回归 + S3 专项）=="
python -m pytest -q tests/

echo "== [4/6] 三基线实验（serial,naive,runtime x repeat 3）=="
RESULT="results/s3-$(date +%Y%m%d-%H%M%S)-$$.json"
python bench/bench.py --baseline serial,naive,runtime --repeat 3 --out "$RESULT"

echo "== [5/6] JSON 合法性校验（七项字段逐条核对见 results-schema.md）=="
python -m json.tool "$RESULT" > /dev/null && echo "JSON 合法：$RESULT"

echo "== [6/6] 三基线绘图（--in/--out，图例 naive (FIFO)）=="
python bench/plot.py --in "$RESULT" --out figures/

echo "一键复现完成：$RESULT"
