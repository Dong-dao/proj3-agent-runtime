"""读取实验结果 JSON，绘制三基线总完成时间对比图（T3 实验与数据）。

CLI（S3 分工 12/05 / run_all.sh 第 6 步冻结口径）：
    python bench/plot.py --in results/s3-<负载>-<时间戳>.json --out figures/

输出：
- 每个负载一张三基线对比图（带误差棒、单位、负载配置、naive (FIFO) 图例）；
- 多负载时另出一张总览图（负载 × 三基线分组柱状）。

兼容旧 S1 数据：只有 serial / naive 两组时也能出图，不报错。
正式图表只使用 openEuler + Python 3.11 的数据；Windows 调试数据的
meta.data_source=debug_tracemalloc 会在图上标注，不能当性能证据。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean, stdev

import matplotlib.pyplot as plt

BASELINES = ("serial", "naive", "runtime")
LABELS = {"serial": "serial", "naive": "naive (FIFO)", "runtime": "runtime"}
COLORS = {"serial": "#376da5", "naive": "#e58d40", "runtime": "#4c9a6a"}

# 展示用负载配置摘要，镜像 S3-01 第 2 节冻结值；不参与计算，改参数先看该文档。
LOAD_INFO = {
    "L1_shallow": "5 tasks | prefix 512 B | writes 1/agent | no fault",
    "L2_medium": "6 tasks incl. 1 spawned | prefix 2 KiB | writes 2/agent | A2 timeout@S2a",
    "L3_deep": "7 tasks incl. 1 spawned | prefix 8 KiB | writes 4/agent | trim 4096 B | A2 timeout@S2a+S2b",
}


def _group_runs(results: dict) -> dict[str, dict[str, list[float]]]:
    """按 load -> baseline 归集 makespan_ms；缺字段的原始记录跳过。"""
    grouped: dict[str, dict[str, list[float]]] = {}
    for run in results.get("runs", []):
        load = str(run.get("load", "s1_abc_stub"))
        baseline = str(run.get("baseline", ""))
        try:
            value = float(run["metrics"]["makespan_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        grouped.setdefault(load, {}).setdefault(baseline, []).append(value)
    return grouped


def _err(values: list[float]) -> float:
    """三次重复画样本标准差；只有一次时误差棒为 0。"""
    return stdev(values) if len(values) > 1 else 0.0


def _caption(results: dict, load: str) -> str:
    meta = results.get("meta", {})
    bits = [f"seed={meta.get('seed', '-')}", f"repeat={meta.get('repeat', '-')}"]
    info = LOAD_INFO.get(load)
    if info:
        bits.append(info)
    if meta.get("data_source") == "debug_tracemalloc":
        bits.append("Windows debug: tracemalloc (not official evidence)")
    return " | ".join(bits)


def _plot_load(load: str, series: dict[str, list[float]],
               results: dict, out_dir: Path, prefix: str) -> Path:
    present = [b for b in BASELINES if series.get(b)]
    fig, ax = plt.subplots(figsize=(8, 5))
    means = [mean(series[b]) for b in present]
    bars = ax.bar(
        [LABELS[b] for b in present], means,
        yerr=[_err(series[b]) for b in present],
        color=[COLORS[b] for b in present], capsize=5,
    )
    ax.bar_label(bars, fmt="%.1f", padding=8)
    ax.set_xlabel("Execution mode")
    ax.set_ylabel("Mean makespan (ms)")
    ax.set_ylim(0, (max(means) + max(_err(series[b]) for b in present)) * 1.25 or 1)
    counts = ", ".join(f"{LABELS[b]}={len(series[b])}" for b in present)
    ax.set_title(f"{load} — makespan (mean ± SD)")
    ax.text(0.5, 0.97, f"n: {counts}", transform=ax.transAxes,
            ha="center", va="top", fontsize=9, color="#555555")
    ax.text(0.5, -0.22, _caption(results, load), transform=ax.transAxes,
            ha="center", va="top", fontsize=8, color="#555555")
    fig.tight_layout()
    path = out_dir / f"{prefix}-{load}-makespan.png"
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


def _plot_overview(grouped: dict[str, dict[str, list[float]]],
                   results: dict, out_dir: Path, prefix: str) -> Path:
    loads = sorted(grouped)
    present = [b for b in BASELINES if any(grouped[l].get(b) for l in loads)]
    absent = [b for b in BASELINES if b not in present]  # 所有负载都无数据
    fig, ax = plt.subplots(figsize=(9, 5))
    width = 0.8 / max(1, len(present))
    xs = range(len(loads))
    missing: list[str] = []
    for i, baseline in enumerate(present):
        offsets, means, errs = [], [], []
        for x, load in enumerate(loads):
            values = grouped[load].get(baseline)
            if not values:  # 未采集：不画柱、不填 0，避免伪装成测量结果
                missing.append(f"{load}/{baseline}")
                continue
            offsets.append(x - 0.4 + width * (i + 0.5))
            means.append(mean(values))
            errs.append(_err(values))
        if offsets:  # 该基线在该负载上有数据才画
            ax.bar(offsets, means, width, yerr=errs, capsize=4,
                   label=LABELS[baseline], color=COLORS[baseline])
    ax.set_xticks(list(xs), loads)
    ax.set_xlabel("Load")
    ax.set_ylabel("Mean makespan (ms)")
    ax.set_title("S3 three baselines — makespan by load (mean ± SD)")
    ax.legend()
    caption = _caption(results, "multi-load")
    if missing:
        caption += " | no data (some loads): " + ", ".join(missing)
    if absent:
        caption += " | no data (all loads): " + ", ".join(LABELS[b] for b in absent)
    ax.text(0.5, -0.20, caption, transform=ax.transAxes,
            ha="center", va="top", fontsize=8, color="#555555")
    fig.tight_layout()
    path = out_dir / f"{prefix}-overview-makespan.png"
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="三基线结果绘图（--in/--out）")
    parser.add_argument("--in", dest="results_file", type=Path, required=True,
                        help="输入 results.json")
    parser.add_argument("--out", dest="out", type=Path, default=Path("figures"),
                        help="输出目录；传 .png 路径时按其所在目录与文件名前缀输出")
    args = parser.parse_args()

    if not args.results_file.is_file():
        parser.error(f"结果文件不存在：{args.results_file}")
    try:
        with args.results_file.open(encoding="utf-8") as file:
            results = json.load(file)
    except json.JSONDecodeError as exc:
        parser.error(
            f"结果文件不是合法 JSON：{args.results_file} "
            f"（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）"
        )
    except UnicodeDecodeError as exc:
        parser.error(f"结果文件不是 UTF-8 编码：{args.results_file}（{exc.reason}）")
    except OSError as exc:
        parser.error(f"结果文件读取失败：{args.results_file}（{exc.strerror or exc}）")
    if not isinstance(results, dict):
        parser.error(f"结果文件顶层必须是 JSON 对象：{args.results_file}")

    grouped = _group_runs(results)
    if not grouped:
        parser.error("结果文件里没有可绘制的 runs[].metrics.makespan_ms")

    if args.out.suffix.lower() == ".png":
        out_dir, prefix = args.out.parent, args.out.stem
    else:
        out_dir, prefix = args.out, args.results_file.stem
    out_dir.mkdir(parents=True, exist_ok=True)

    written = []
    for load, series in sorted(grouped.items()):
        written.append(_plot_load(load, series, results, out_dir, prefix))
    if len(grouped) > 1:
        written.append(_plot_overview(grouped, results, out_dir, prefix))
    for path in written:
        print(f"已保存对比图：{path.resolve()}")


if __name__ == "__main__":
    main()
