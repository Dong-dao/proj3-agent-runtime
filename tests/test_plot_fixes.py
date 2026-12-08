"""T3 第三阶段专项：plot.py D1/D2/D3 修复验收（独立文件，不改核心代码）。

D1 overview 缺失基线不画 0 / D2 标题逐基线标注样本数 /
D3 JSON 异常友好处理 / 回归：旧 S1 JSON 兼容。
合成 JSON 与图片落在本文件的 pytest tmp_path，不碰仓库 results/ 与 figures/。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# 无头环境（openEuler / CI / 无 Tcl-Tk 的精简 Python）必须用 Agg，
# 否则 import matplotlib.pyplot 会选 Tk 后端并抛 TclError。
import matplotlib
matplotlib.use("Agg")

ROOT = Path(__file__).resolve().parent.parent
# 用当前解释器，不写死个人机器路径（原硬编码 D:/Anaconda/python.exe 在
# openEuler / 其他成员机器 / CI 上不存在，导致子进程 FileNotFoundError）。
PY = sys.executable
PLOT = ROOT / "bench" / "plot.py"
sys.path.insert(0, str(ROOT / "bench"))
import plot  # noqa: E402


def _cli(inp, out):
    env = dict(os.environ, MPLBACKEND="Agg")
    return subprocess.run(
        [PY, str(PLOT), "--in", str(inp), "--out", str(out)],
        capture_output=True, text=True, env=env,
    )


def _write(tmp_path, name, runs, meta=None):
    p = tmp_path / name
    p.write_text(json.dumps({"meta": meta or {}, "runs": runs}, ensure_ascii=False),
                 encoding="utf-8")
    return p


def _run(v, b, load):
    return {"baseline": b, "load": load, "repeat": 1,
            "metrics": {"makespan_ms": v}}


# ---- D1：overview 缺失基线不得显示为 0 ------------------------------------
def test_D1_missing_baseline_not_drawn_as_zero(tmp_path, monkeypatch):
    grouped = {
        "L1_shallow": {"serial": [100.0], "naive": [80.0], "runtime": [70.0]},
        "L2_medium": {"serial": [200.0], "naive": [160.0]},  # 缺 runtime
        "L3_deep": {"serial": [300.0], "runtime": [210.0]},  # 缺 naive
    }
    import matplotlib.pyplot as plt
    orig = plt.Axes.bar
    calls = []
    def spy(self, *a, **k):
        calls.append((k.get("label"), list(a[0]), list(a[1])))
        return orig(self, *a, **k)
    monkeypatch.setattr(plt.Axes, "bar", spy)

    out = tmp_path / "d1"
    out.mkdir()
    plot._plot_overview(grouped, {"meta": {}}, out, "D1")

    by_label = {lab: (xs, hs) for lab, xs, hs in calls}
    assert 0.0 not in by_label["naive (FIFO)"][1]   # naive 无 0 假数据
    assert 0.0 not in by_label["runtime"][1]        # runtime 无 0 假数据
    assert len(by_label["naive (FIFO)"][0]) == 2     # L1/L2 有，L3 无
    assert len(by_label["runtime"][0]) == 2          # L1/L3 有，L2 无
    assert (out / "D1-overview-makespan.png").is_file()


def test_D1_missing_note_in_caption(tmp_path, monkeypatch):
    """图注明确列出缺失项，不把缺失当有效测量。"""
    grouped = {
        "L1_shallow": {"serial": [100.0], "naive": [80.0], "runtime": [70.0]},
        "L2_medium": {"serial": [200.0], "naive": [160.0]},
    }
    import matplotlib.pyplot as plt
    seen = []
    orig = plt.Axes.text
    def spy(self, x, y, s, **k):
        seen.append(s)
        return orig(self, x, y, s, **k)
    monkeypatch.setattr(plt.Axes, "text", spy)
    out = tmp_path / "d1cap"
    out.mkdir()
    plot._plot_overview(grouped, {"meta": {}}, out, "CAP")
    joined = " ".join(str(s) for s in seen)
    assert "no data (some loads)" in joined
    assert "L2_medium/runtime" in joined


def test_D1_only_serial_runtime_single_load(tmp_path):
    """某负载只有 serial+runtime、无 naive：不出 naive=0。"""
    runs = [_run(100, "serial", "L1_shallow"), _run(80, "runtime", "L1_shallow")]
    inp = _write(tmp_path, "d1_two.json", runs, {"seed": 1, "repeat": 1})
    out = tmp_path / "d1two"
    cp = _cli(inp, out)
    assert cp.returncode == 0, cp.stderr
    grp = plot._group_runs(json.loads(inp.read_text(encoding="utf-8")))
    plotted = [b for b in plot.BASELINES if grp["L1_shallow"].get(b)]
    assert plotted == ["serial", "runtime"]
    assert "naive" not in plotted


# ---- D2：标题逐基线标注样本数 ----------------------------------------------
def test_D2_title_lists_each_baseline_n(tmp_path, monkeypatch):
    """样本数移到子标题(ax.text)，主标题只留简短的 load — mean ± SD。"""
    series = {
        "serial": [100.0, 105.0, 95.0],   # 3
        "naive": [80.0, 82.0],             # 2
        "runtime": [70.0],                 # 1
    }
    import matplotlib.pyplot as plt
    titles, texts = [], []
    ot = plt.Axes.set_title
    ox = plt.Axes.text
    def spy_title(self, label, *a, **k):
        titles.append(label)
        return ot(self, label, *a, **k)
    def spy_text(self, x, y, s, **k):
        texts.append(str(s))
        return ox(self, x, y, s, **k)
    monkeypatch.setattr(plt.Axes, "set_title", spy_title)
    monkeypatch.setattr(plt.Axes, "text", spy_text)
    out = tmp_path / "d2"
    out.mkdir()
    plot._plot_load("L1_shallow", series, {"meta": {}}, out, "D2")

    title = titles[-1]
    assert title == "L1_shallow — makespan (mean ± SD)"  # 主标题无 n，不会过长
    n_line = [t for t in texts if t.startswith("n:")][-1]
    assert "serial=3" in n_line
    assert "naive (FIFO)=2" in n_line
    assert "runtime=1" in n_line
    assert "n=3" not in n_line  # 不再用单一 n 代表全部

    # 主标题渲染宽度应小于 axes 宽度（不再溢出）
    fig, ax = plt.subplots(figsize=(8, 5), dpi=150)
    ax.set_title(title)
    fig.canvas.draw()
    tb = ax.title.get_window_extent(renderer=fig.canvas.get_renderer())
    assert tb.width <= ax.bbox.width
    plt.close(fig)


# ---- D3：JSON 异常友好处理 -------------------------------------------------
def test_D3_empty_file(tmp_path):
    bad = tmp_path / "empty.json"
    bad.write_text("", encoding="utf-8")
    cp = _cli(bad, tmp_path / "x")
    assert cp.returncode != 0
    assert "Traceback" not in cp.stderr
    assert "JSON" in cp.stderr or "合法" in cp.stderr


def test_D3_broken_json(tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    cp = _cli(bad, tmp_path / "x")
    assert cp.returncode != 0
    assert "Traceback" not in cp.stderr
    assert "第 1 行" in cp.stderr


def test_D3_valid_json(tmp_path):
    runs = [_run(100, b, "L1_shallow") for b in ("serial", "naive", "runtime")]
    good = _write(tmp_path, "good.json", runs, {"seed": 1, "repeat": 1})
    cp = _cli(good, tmp_path / "goodfig")
    assert cp.returncode == 0, cp.stderr
    assert "已保存" in cp.stdout


def test_D3_non_dict_top_level(tmp_path):
    bad = tmp_path / "list.json"
    bad.write_text("[1,2,3]", encoding="utf-8")
    cp = _cli(bad, tmp_path / "x")
    assert cp.returncode != 0
    assert "Traceback" not in cp.stderr
    assert "JSON 对象" in cp.stderr


# ---- 回归：旧 S1 JSON（含 fifo）仍兼容 -------------------------------------
def test_regression_legacy_s1_still_works(tmp_path):
    runs = []
    for i, b in enumerate(("serial", "fifo", "runtime"), 1):
        for r in (1, 2, 3):
            runs.append(_run(60 + r, b, "s1_abc_stub"))
    inp = _write(tmp_path, "legacy.json", runs, {"seed": 20261111, "repeat": 3})
    out = tmp_path / "legacyfig"
    cp = _cli(inp, out)
    assert cp.returncode == 0, cp.stderr
    assert len(list(out.glob("*.png"))) == 1


# ---- 第四阶段：D1 全缺失 / D2 子标题 --------------------------------------
def _caption_texts(monkeypatch, grouped):
    """spy ax.text 与 ax.bar，返回 (图注串, bar调用列表)，savefig 置 no-op 不落盘。"""
    import matplotlib.pyplot as plt
    from matplotlib.figure import Figure
    monkeypatch.setattr(Figure, "savefig", lambda self, *a, **k: None)
    seen, calls = [], []
    ot, ob = plt.Axes.text, plt.Axes.bar
    def spy_text(self, x, y, s, **k):
        seen.append(str(s))
        return ot(self, x, y, s, **k)
    def spy_bar(self, *a, **k):
        calls.append((k.get("label"), list(a[0]), list(a[1])))
        return ob(self, *a, **k)
    monkeypatch.setattr(plt.Axes, "text", spy_text)
    monkeypatch.setattr(plt.Axes, "bar", spy_bar)
    plot._plot_overview(grouped, {"meta": {"seed": 1, "repeat": 3}}, Path("C:/tmp"), "T")
    return " ".join(seen), calls


def test_D1_runtime_absent_in_all_loads_is_reported(tmp_path, monkeypatch):
    """runtime 在所有负载都缺失：不画柱、不进图例，但图注明示 all loads。"""
    grouped = {
        "L1_shallow": {"serial": [100.0], "naive": [80.0]},
        "L2_medium": {"serial": [200.0], "naive": [160.0]},
    }
    cap, calls = _caption_texts(monkeypatch, grouped)
    assert "no data (all loads)" in cap
    assert "runtime" in cap
    assert "no data (some loads)" not in cap
    labels = [lab for lab, _, _ in calls]
    assert labels == ["serial", "naive (FIFO)"]  # 顺序与命名保持
    assert not any("runtime" in str(lab) for lab in labels)


def test_D1_naive_missing_in_one_load(tmp_path, monkeypatch):
    """naive 只在一个负载缺失：归为 some loads，柱位只出现在有数据的负载。"""
    grouped = {
        "L1_shallow": {"serial": [100.0], "naive": [80.0], "runtime": [70.0]},
        "L2_medium": {"serial": [200.0], "runtime": [150.0]},   # 缺 naive
        "L3_deep": {"serial": [300.0], "naive": [240.0], "runtime": [210.0]},
    }
    cap, calls = _caption_texts(monkeypatch, grouped)
    assert "no data (some loads)" in cap
    assert "L2_medium/naive" in cap
    assert "no data (all loads)" not in cap
    by = {lab: (xs, hs) for lab, xs, hs in calls}
    assert 1.0 not in by["naive (FIFO)"][0]  # L2 位置无 naive 柱
    assert 0.0 not in by["naive (FIFO)"][1]  # 无假 0


def test_D1_all_baselines_present(tmp_path, monkeypatch):
    """三基线齐全：图注无缺失说明，三条柱位齐全。"""
    grouped = {
        lid: {"serial": [100.0], "naive": [80.0], "runtime": [70.0]}
        for lid in ("L1_shallow", "L2_medium", "L3_deep")
    }
    cap, calls = _caption_texts(monkeypatch, grouped)
    assert "no data" not in cap
    assert [lab for lab, _, _ in calls] == ["serial", "naive (FIFO)", "runtime"]
    assert all(len(xs) == 3 for _, xs, _ in calls)


def test_D1_no_fake_zero_height_bars(tmp_path, monkeypatch):
    """任何缺失场景都不得出现高度 0 的柱。"""
    grouped = {
        "L1_shallow": {"serial": [100.0], "runtime": [70.0]},  # 缺 naive
        "L2_medium": {"serial": [200.0], "naive": [160.0]},    # 缺 runtime
    }
    cap, calls = _caption_texts(monkeypatch, grouped)
    for lab, xs, hs in calls:
        assert all(h != 0.0 for h in hs), (lab, hs)
        assert "no data (some loads)" in cap


def test_D1_missing_note_accuracy(tmp_path, monkeypatch):
    """图注同时含部分缺失与全部缺失时，两类表述各自准确。"""
    grouped = {
        "L1_shallow": {"serial": [100.0]},                       # naive/runtime 缺于此
        "L2_medium": {"serial": [200.0], "naive": [160.0]},      # runtime 缺于此
    }
    cap, calls = _caption_texts(monkeypatch, grouped)
    # runtime 在两负载都无 -> all loads
    assert "no data (all loads)" in cap and "runtime" in cap
    # naive 只在 L1 缺 -> some loads
    assert "no data (some loads)" in cap and "L1_shallow/naive" in cap
    assert [lab for lab, _, _ in calls] == ["serial", "naive (FIFO)"]


def test_D2_subtitle_counts_all_baselines(tmp_path, monkeypatch):
    """子标题逐基线显示 n，且 n 与各列表实际长度一致。"""
    series = {"serial": [1.0], "naive": [1.0, 2.0], "runtime": [1.0, 2.0, 3.0]}
    import matplotlib.pyplot as plt
    from matplotlib.figure import Figure
    monkeypatch.setattr(Figure, "savefig", lambda self, *a, **k: None)
    texts = []
    ox = plt.Axes.text
    monkeypatch.setattr(plt.Axes, "text",
                        lambda self, x, y, s, **k: (texts.append(str(s)), ox(self, x, y, s, **k))[1])
    out = tmp_path / "d2sub"
    out.mkdir()
    plot._plot_load("L1_shallow", series, {"meta": {}}, out, "Z")
    line = [t for t in texts if t.startswith("n:")][-1]
    for b in ("serial", "naive", "runtime"):
        assert f"{plot.LABELS[b]}={len(series[b])}" in line
