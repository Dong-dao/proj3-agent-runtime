#!/usr/bin/env bash
# 一键复现脚本（T2 陈苗苗建；S6 纳入 S4 三策略）—— 契约② 命令链，Python 3.11 专用
# 用法：bash run_all.sh   （openEuler / Linux；Windows Git Bash 需设 PY311 环境变量）
# 步骤：建 3.11 venv -> 装锁依赖 -> 全量单测
#       -> S3 三基线实验(serial,naive,runtime) -> json.tool -> plot.py 绘图（s3- 归档）
#       -> S4 三策略实验(cow-whole,cow-two-seg,cow-block) -> json.tool（s4- 归档）
# S3 与 S4 严格分图分表：s3- 文件名给 plot.py 出三基线 makespan 图；
# s4- 不喂 plot.py（该脚本只认 serial/naive/runtime 的 makespan，喂 cow-* 会画空图），
# S4 图用归档的 figures/s4-*.png，勿混算。
# 原始 JSON 只追加不覆盖：每次运行单独生成时间戳文件。
set -e
cd "$(dirname "$0")"

# --- 锁定 Python 3.11：优先 PY311 环境变量，其次 python3.11，最后 python3（须为 3.11.x）---
PY="${PY311:-}"
if [ -z "$PY" ]; then
  if command -v python3.11 >/dev/null 2>&1; then PY=python3.11
  elif command -v python3 >/dev/null 2>&1; then PY=python3
  else PY=python
  fi
fi
echo "使用解释器: $($PY --version 2>&1) ($PY)"
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)'; then
  echo "错误：本脚本要求 Python 3.11.x（技术栈锁定）。请安装 3.11 或设置 PY311 指向 3.11 解释器。" >&2
  exit 1
fi

echo "== [1/8] 建虚拟环境（Python 3.11）=="
# 已有 .venv 若不是 3.11，先移除再重建（venv 复用不会自动切换解释器）
VPY=""
if [ -x .venv/bin/python ]; then VPY=.venv/bin/python
elif [ -f .venv/Scripts/python.exe ]; then VPY=.venv/Scripts/python.exe
fi
if [ -n "$VPY" ]; then
  if ! "$VPY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)' 2>/dev/null; then
    echo "检测到 .venv 不是 Python 3.11，重建中..."
    rm -rf .venv
  fi
fi
"$PY" -m venv .venv
if [ -f .venv/bin/activate ]; then source .venv/bin/activate; else source .venv/Scripts/activate; fi

echo "== [2/8] 安装锁定依赖（requirements.lock，3.11 兼容版本）=="
python -m pip install -q -r requirements.lock

echo "== [3/8] 全量单测（S1/S2 回归 + S3/S4 专项）=="
python -m pytest -q tests/

echo "== [4/8] S3 三基线实验（serial,naive,runtime x repeat 3）=="
S3_RESULT="results/s3-$(date +%Y%m%d-%H%M%S)-$$.json"
python bench/bench.py --baseline serial,naive,runtime --repeat 3 --out "$S3_RESULT"

echo "== [5/8] S3 JSON 合法性校验（七项字段见 results-schema.md）=="
python -m json.tool "$S3_RESULT" > /dev/null && echo "JSON 合法：$S3_RESULT"

echo "== [6/8] S3 三基线绘图（--in/--out，图例 naive (FIFO)）=="
python bench/plot.py --in "$S3_RESULT" --out figures/

echo "== [7/8] S4 三策略实验（cow-whole,cow-two-seg,cow-block，两类负载 x repeat 3）=="
S4_RESULT="results/s4-$(date +%Y%m%d-%H%M%S)-$$.json"
python bench/bench.py --baseline cow-whole,cow-two-seg,cow-block --repeat 3 --out "$S4_RESULT"

echo "== [8/8] S4 JSON 合法性校验（s4- 独立归档；绘图跳过，用归档 figures/s4-*.png）=="
python -m json.tool "$S4_RESULT" > /dev/null && echo "JSON 合法：$S4_RESULT"

echo "一键复现完成：S3=$S3_RESULT  S4=$S4_RESULT"
