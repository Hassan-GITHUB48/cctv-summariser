"""Turn bench/results/bench.json into RESULTS.md and one chart.

python -m bench.render      # re-render without re-running the benchmark
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

EVERY_FRAME = "every frame"
BASIS = "vs every-frame YOLO detections, not human labels"
MODES = ("scene", "interval", "hybrid", EVERY_FRAME)
ACCENT, GREY, INK, MUTED = "#2a78d6", "#8a8f98", "#0b0b0b", "#52514e"


def _total(config: dict) -> float:
    return median(config["total_s"])


def _spread(values: list[float]) -> str:
    """How far the slowest run was above the fastest, as a percentage of the median."""
    return f"{(max(values) - min(values)) / median(values):.0%}"


def _found(pair: list[int]) -> str:
    hit, total = pair
    return f"{hit}/{total} ({hit / total:.0%})" if total else "n/a"


def _table(header: list[str], rows: list[list[str]], numeric: bool = True) -> str:
    align = ["---"] + ["---:" if numeric else "---"] * (len(header) - 1)
    return "\n".join("| " + " | ".join(row) + " |" for row in [header, align, *rows])


def sampling_table(clips: dict) -> str:
    rows = []
    for name, clip in clips.items():
        base = _total(clip["configs"][EVERY_FRAME])
        for mode in MODES:
            c = clip["configs"][mode]
            rows.append(
                [
                    f"{name}: {mode}",
                    f"{c['frames']:,}",
                    f"{_total(c):.2f}s",
                    f"{base / _total(c):.1f}x",
                    _spread(c["total_s"]),
                    f"{c['detections']:,}",
                    _found(c["found_of_visible_0.5s"]),
                    _found(c["found_of_visible_2s"]),
                ]
            )
    header = ["Clip and mode", "Frames", "Time", "Speed-up", "Spread", "Detections"]
    return _table([*header, "Recall vs YOLO (visible 0.5s+)", "Recall vs YOLO (visible 2s+)"], rows)


def totals(clips: dict, mode: str, visible: str) -> str:
    """Objects found across all clips together."""
    pairs = [c["configs"][mode][f"found_of_visible_{visible}"] for c in clips.values()]
    return _found([sum(p[0] for p in pairs), sum(p[1] for p in pairs)])


def totals_table(clips: dict) -> str:
    rows = [[mode, totals(clips, mode, "0.5s"), totals(clips, mode, "2s")] for mode in MODES]
    return _table(["Mode", "Recall vs YOLO (visible 0.5s+)", "Recall vs YOLO (visible 2s+)"], rows)


def offsets_table(clips: dict) -> str:
    rows = []
    for name, clip in clips.items():
        cells = [name]
        for values in clip["interval_recall_by_offset"].values():
            cells.append(f"{median(values):.0%} ({min(values):.0%} to {max(values):.0%})")
        rows.append(cells)
    return _table(
        [
            "Interval sampling, every possible start frame",
            "Recall vs YOLO (visible 0.5s+)",
            "Recall vs YOLO (visible 2s+)",
        ],
        rows,
    )


def decoders_table(clips: dict) -> str:
    rows = []
    for name, clip in clips.items():
        c = clip["configs"]["decoders"]
        seek, forward = median(c["seek_s"]), median(c["forward_s"])
        rows.append([name, str(c["frames"]), f"{seek:.3f}s", f"{forward:.3f}s", f"{seek / forward:.1f}x"])
    return _table(["Clip", "Frames read", "Seek to each frame", "Decode forward", "Speed-up"], rows)


def workers_table(clips: dict) -> str:
    rows = []
    for name, clip in clips.items():
        base = clip["configs"][EVERY_FRAME]
        rows.append([f"{name}: 1 process", f"{_total(base):.2f}s", "1.0x", _spread(base["total_s"]), "0s", "1.0x"])
        for label, c in clip["configs"].items():
            if label.endswith("workers"):
                startup = median(c["startup_s"])
                rows.append(
                    [
                        f"{name}: {label}",
                        f"{_total(c):.2f}s",
                        f"{_total(base) / _total(c):.2f}x",
                        _spread(c["total_s"]),
                        f"{startup:.1f}s",
                        f"{_total(base) / (_total(c) + startup):.2f}x",
                    ]
                )
    return _table(["Clip and processes", "Time", "Speed-up", "Spread", "Start-up", "Speed-up incl. start-up"], rows)


def gpu_table(clips: dict) -> str:
    rows = []
    for name, clip in clips.items():
        cpu, gpu = clip["configs"][EVERY_FRAME], clip["configs"]["gpu"]
        cpu_s, gpu_s = median(cpu["detect_s"]), median(gpu["detect_s"])
        rows.append(
            [
                name,
                f"{cpu_s / cpu['frames'] * 1000:.1f} ms",
                f"{gpu_s / gpu['frames'] * 1000:.1f} ms",
                f"{cpu_s / gpu_s:.1f}x",
                f"{cpu['detections']:,} / {gpu['detections']:,}",
            ]
        )
    return _table(["Clip", "CPU per frame", "GPU per frame", "Speed-up", "Detections CPU / GPU"], rows)


def stages_table(clips: dict) -> str:
    rows = []
    for name, clip in clips.items():
        c = clip["configs"]["hybrid"]
        stages = [median(clip["ingest_s"]), median(c["keyframes_s"]), median(c["detect_s"])]
        if "report" in clip:
            stages.append(median(clip["report"]["report_s"]))
        cells = [f"{s:.2f}s" for s in stages] + ["not run"] * (4 - len(stages))
        rows.append([name, f"{clip['source']['duration_s']:.0f}s", *cells, f"{sum(stages):.2f}s"])
    return _table(["Clip", "Footage", "Ingest", "Keyframes", "Detect", "Report (LLM)", "Total"], rows)


def markdown(results: dict) -> str:
    m, clips = results["machine"], results["clips"]
    versions = ", ".join(
        f"{p} {m[p]}" for p in ("torch", "ultralytics", "opencv-python-headless", "scenedetect", "anthropic")
    )
    parts = [
        "# Benchmark results",
        f"_Generated by `python -m bench.run_bench` on {results['date']}. Medians of {results['repeats']} runs; "
        f"spread is slowest minus fastest, relative to the median. {results['rest_s']:g}s rest before each heavy run._",
        "![Processing time against recall vs every-frame YOLO detections, for each clip](speed_vs_recall.png)",
        "## Machine",
        f"{m['chip']} ({m['model']}), {m['cores']} cores ({m['performance_cores']} performance), {m['memory_gb']} GB, "
        f"{m['os']}, on {m['power']} power at the start. Python {m['python']}, {versions}.",
        *results.get("notes", []),
        "## Clips",
        _table(
            ["Clip", "Scene", "Source", "Frames", "Credit"],
            [
                [
                    f"[{name}]({c['url']})",
                    c["scene"],
                    f"{c['source']['width']}x{c['source']['height']}, {c['source']['fps']:g} fps, "
                    f"{c['source']['duration_s']:.0f}s",
                    f"{c['frames']:,}",
                    c["credit"],
                ]
                for name, c in clips.items()
            ],
            numeric=False,
        ),
        "## 1. Sampling modes",
        f"**All recall figures are {BASIS}.** They show what sampling loses compared with running the same "
        "detector on every frame, not how accurate YOLOv8n is: an object YOLO never detects isn't counted as missed.",
        sampling_table(clips),
        "Time covers choosing, decoding and saving frames plus detection, on the CPU with one process. "
        "Each object is one tracked appearance in the every-frame run, and a mode finds it if any frame it kept "
        "contains it. Appearances shorter than 0.5s are left out as detector flicker.",
        f"All clips together ({BASIS}):",
        totals_table(clips),
        "How much of that is luck in where the samples land? Median recall over every possible start, with the range "
        f"({BASIS}):",
        offsets_table(clips),
        "## 2. One process vs several (every frame, CPU)",
        workers_table(clips),
        "Each process decodes and detects its own stretch of the video. CPU threads are divided between processes; "
        "a single process already uses several threads through PyTorch.",
    ]
    if results["gpu"]:
        parts += [f"## 3. CPU vs GPU ({results['gpu'].upper()}, detection on every frame)", gpu_table(clips)]
    parts += ["## 4. Time per stage (hybrid sampling, the pipeline default)", stages_table(clips)]
    parts += ["## 5. Reading keyframes: seeking vs decoding forward (2s interval)", decoders_table(clips)]
    calls = {name: c["report"] for name, c in clips.items() if "report" in c}
    if calls:
        model = next(iter(calls.values()))["model"]
        ranges = "; ".join(
            f"{name} {min(c['report_s']):.1f}s to {max(c['report_s']):.1f}s over {len(c['report_s'])} calls"
            for name, c in calls.items()
        )
        note = f"The report stage is one `{model}` API call, so it varies with API load. Range: {ranges}."
        parts.insert(parts.index(stages_table(clips)) + 1, note)
    return "\n\n".join(parts) + "\n"


def chart(results: dict, path: Path) -> None:
    """Small multiples, one per clip: share of every-frame time (x) against objects found (y)."""
    clips = results["clips"]
    plt.rcParams.update({"font.family": "sans-serif", "font.size": 10})
    fig, axes = plt.subplots(1, len(clips), figsize=(4 * len(clips), 4.2), sharex=True, sharey=True, squeeze=False)
    for ax, (name, clip) in zip(axes[0], clips.items(), strict=True):
        base = _total(clip["configs"][EVERY_FRAME])
        for mode in MODES:
            c = clip["configs"][mode]
            hit, total = c["found_of_visible_0.5s"]
            x, y = _total(c) / base * 100, 100 * hit / total
            color = ACCENT if mode == "hybrid" else GREY
            ax.scatter(x, y, s=70, color=color, edgecolor="white", linewidth=1.5, zorder=3, clip_on=False)
            # hybrid sits just above interval, so their labels go on opposite sides of the marker
            above = mode != "interval"
            ax.annotate(
                f"{mode} {y:.0f}%",
                (x, y),
                xytext=(-8 if mode == EVERY_FRAME else 8, 6 if above else -6),
                textcoords="offset points",
                ha="right" if mode == EVERY_FRAME else "left",
                va="bottom" if above else "top",
                color=INK if mode == "hybrid" else MUTED,
                weight="bold" if mode == "hybrid" else "normal",
            )
        ax.set_title(f"{name} ({clip['configs']['hybrid']['found_of_visible_0.5s'][1]} objects)", loc="left", color=INK)
        ax.set_xlim(0, 105)
        ax.set_ylim(0, 112)
        ax.set_xticks(range(0, 101, 25), [f"{t}%" for t in range(0, 101, 25)])
        ax.set_yticks(range(0, 101, 25), [f"{t}%" for t in range(0, 101, 25)])
        ax.grid(color="#e8e7e3", linewidth=0.8)
        ax.tick_params(length=0, labelcolor=MUTED)
        ax.spines[:].set_visible(False)
        ax.set_xlabel("Processing time, as a share of every-frame", color=MUTED)
    axes[0][0].set_ylabel("Objects found, of those YOLO\nfinds on every frame", color=MUTED)
    fig.suptitle("What each sampling mode costs, and what it finds", x=0.01, ha="left", color=INK, weight="bold")
    fig.text(0.01, 0.01, f"Recall is {BASIS}. Objects visible for 0.5s or more.", color=MUTED, fontsize=9)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(path, dpi=160, facecolor="white")
    plt.close(fig)


def render(results: dict, out: Path) -> None:
    """Write RESULTS.md and speed_vs_recall.png into ``out``."""
    (out / "RESULTS.md").write_text(markdown(results))
    chart(results, out / "speed_vs_recall.png")


if __name__ == "__main__":
    folder = Path(__file__).parent / "results"
    render(json.loads((folder / "bench.json").read_text()), folder)
