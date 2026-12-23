"""Benchmark sampling modes, worker counts, CPU vs GPU and per-stage time on public clips.

    python -m bench.run_bench                  # everything; needs ANTHROPIC_API_KEY for the report stage
    python -m bench.run_bench --skip-report    # no LLM calls
    python -m bench.run_bench --report-only    # add more report-stage timings to the saved results

Every configuration runs ``--repeats`` times and the median is reported. Configurations are
interleaved, the order flips each round, and the machine rests before each heavy one, so heat
or background load doesn't favour any of them.
Raw timings go to bench/results/bench.json; ``bench.render`` turns them into the table and chart.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import platform
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path

import torch
from dotenv import load_dotenv

from bench.clips import CLIPS, Clip, fetch
from bench.metrics import build_tracks, recall, recall_by_offset
from bench.render import render
from pipeline import detect, incidents, ingest, keyframes, report

RESULTS = Path(__file__).parent / "results"
INTERVAL_S = 2.0  # the pipeline's default interval and hybrid maximum gap
WORKERS = (2, 4, 8)
EVERY_FRAME = "every frame"
RECORDING_START = datetime(2026, 11, 16, 23, 58, 40)  # gives the report stage clock times to write about


def sysctl(name: str) -> str:
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def machine() -> dict:
    """Specs and conditions that affect the timings."""
    mac = platform.system() == "Darwin"
    battery = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout if mac else ""
    return {
        "chip": sysctl("machdep.cpu.brand_string") if mac else platform.processor(),
        "model": sysctl("hw.model") if mac else platform.machine(),
        "cores": os.cpu_count(),
        "performance_cores": int(sysctl("hw.perflevel0.physicalcpu") or 0) if mac else None,
        "memory_gb": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30),
        "os": f"macOS {platform.mac_ver()[0]}" if mac else platform.platform(),
        "power": ("battery" if "Battery Power" in battery else "mains") if mac else "unknown",
        "load_before": round(os.getloadavg()[0], 2),
        "python": platform.python_version(),
        **{p: version(p) for p in ("torch", "ultralytics", "opencv-python-headless", "scenedetect", "anthropic")},
    }


def select_frames(video: Path, mode: str, out_dir: Path) -> list[keyframes.Keyframe]:
    """The pipeline's keyframe stage, plus an every-frame mode that only the benchmark needs."""
    if mode == EVERY_FRAME:
        _, count = keyframes._fps_and_count(video)
        return keyframes.save_frames(video, list(range(count)), out_dir)
    return keyframes.extract(video, out_dir, mode, interval_s=INTERVAL_S, max_gap_s=INTERVAL_S)


def run_sampling(video: Path, mode: str, device: str | None = None) -> dict:
    """Time the keyframe and detect stages for one sampling mode."""
    with tempfile.TemporaryDirectory() as tmp:
        start = time.perf_counter()
        frames = select_frames(video, mode, Path(tmp))
        middle = time.perf_counter()
        events = [e.to_dict() for e in detect.detect(frames, device=device)]
        end = time.perf_counter()
    return {
        "keyframes_s": middle - start,
        "detect_s": end - middle,
        "total_s": end - start,
        "frames": len(frames),
        "events": events,
    }


def run_decoders(video: Path) -> dict:
    """Read the interval-mode frames by seeking to each one, then by decoding forward."""
    indices = keyframes.interval_frame_indices(*keyframes._fps_and_count(video), INTERVAL_S)
    times = {}
    threshold = keyframes.SEEK_THRESHOLD
    try:
        for name, value in (("seek_s", -1), ("forward_s", threshold)):
            keyframes.SEEK_THRESHOLD = value
            with tempfile.TemporaryDirectory() as tmp:
                start = time.perf_counter()
                keyframes.save_frames(video, indices, Path(tmp))
                times[name] = time.perf_counter() - start
    finally:
        keyframes.SEEK_THRESHOLD = threshold
    return {**times, "total_s": sum(times.values()), "frames": len(indices), "detections": 0}


# --- multiprocess decoding and detection -------------------------------------------------


def _init_worker(threads: int, ready: mp.synchronize.Barrier) -> None:
    torch.set_num_threads(threads)
    warm_up()
    ready.wait()


def _process_chunk(video: Path, indices: list[int], out_dir: Path) -> int:
    return len(detect.detect(keyframes.save_frames(video, indices, out_dir)))


def run_workers(video: Path, workers: int) -> dict:
    """Split every frame of ``video`` into contiguous chunks, one process each.

    CPU threads are shared out between the processes, so they don't compete for cores. Start-up
    (importing PyTorch and loading the model in each process) is timed separately.
    """
    _, count = keyframes._fps_and_count(video)
    bounds = [count * i // workers for i in range(workers + 1)]
    ctx = mp.get_context("spawn")
    ready = ctx.Barrier(workers + 1)
    with tempfile.TemporaryDirectory() as tmp:
        start = time.perf_counter()
        with ctx.Pool(workers, _init_worker, (max(1, os.cpu_count() // workers), ready)) as pool:
            ready.wait()
            middle = time.perf_counter()
            jobs = [(video, list(range(a, b)), Path(tmp) / str(a)) for a, b in zip(bounds, bounds[1:], strict=False)]
            detections = sum(pool.starmap(_process_chunk, jobs, chunksize=1))
            end = time.perf_counter()
    return {"startup_s": middle - start, "total_s": end - middle, "frames": count, "detections": detections}


def warm_up(device: str | None = None) -> None:
    """Load the model and run it once, so no timed run pays for first-use set-up."""
    detect.load_model.cache_clear()
    with tempfile.TemporaryDirectory() as tmp:
        import cv2
        import numpy as np

        path = Path(tmp) / "blank.jpg"
        cv2.imwrite(str(path), np.zeros((720, 1280, 3), dtype=np.uint8))
        detect.detect([keyframes.Keyframe(0, 0.0, path)] * 3, device=device)


# --- the benchmark -----------------------------------------------------------------------


def bench_clip(clip: Clip, video: Path, repeats: int, gpu: str | None, rest_s: float) -> dict:
    """All local (non-LLM) measurements for one clip, given its normalised video."""
    configs: dict[str, Callable[[], dict]] = {
        mode: lambda mode=mode: run_sampling(video, mode) for mode in ("scene", "interval", "hybrid", EVERY_FRAME)
    }
    configs["decoders"] = lambda: run_decoders(video)
    for n in WORKERS:
        configs[f"{n} workers"] = lambda n=n: run_workers(video, n)

    runs: dict[str, list[dict]] = {name: [] for name in (*configs, *(["gpu"] if gpu else []))}
    for r in range(repeats):
        warm_up()
        for name in list(configs) if r % 2 == 0 else reversed(configs):
            if name == EVERY_FRAME or name.endswith("workers"):
                time.sleep(rest_s)
            runs[name].append(configs[name]())
            print(f"  round {r + 1} {name}: {runs[name][-1]['total_s']:.2f}s", flush=True)
        if gpu:
            warm_up(gpu)
            time.sleep(rest_s)
            runs["gpu"].append(run_sampling(video, EVERY_FRAME, device=gpu))
            print(f"  round {r + 1} gpu: {runs['gpu'][-1]['total_s']:.2f}s", flush=True)

    fps, count = keyframes._fps_and_count(video)
    truth = runs[EVERY_FRAME][0]["events"]
    tracks = build_tracks(truth, fps)
    step = round(fps * INTERVAL_S)
    out = {"scene": clip.scene, "credit": clip.credit, "url": clip.url, "fps": fps, "frames": count, "configs": {}}
    out["interval_recall_by_offset"] = {
        f"{s:g}s": [round(r, 3) for r in recall_by_offset(tracks, truth, fps, step, s)] for s in (0.5, INTERVAL_S)
    }
    for name, results in runs.items():
        first = results[0]
        events = first.get("events")
        out["configs"][name] = {
            "frames": first["frames"],
            "detections": len(events) if events is not None else first["detections"],
            **{k: [round(x[k], 3) for x in results] for k in first if k.endswith("_s")},
        }
        if events is not None:
            out["configs"][name]["found_of_visible_0.5s"] = recall(tracks, events, fps, 0.5)
            out["configs"][name]["found_of_visible_2s"] = recall(tracks, events, fps, INTERVAL_S)
    out["hybrid_events"] = runs["hybrid"][0]["events"]
    return out


def bench_report(events: list[dict], duration_s: float, repeats: int) -> dict:
    """Time the LLM report stage on the incidents that hybrid sampling finds."""
    candidates = incidents.group_events(events, duration_s, recording_start=RECORDING_START)
    groups = incidents.group_incidents(candidates)
    sampling = {"mode": "hybrid", "interval_s": None, "max_gap_s": INTERVAL_S}
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        _, model = report.generate_report(groups, {"duration_s": duration_s}, sampling, RECORDING_START)
        times.append(round(time.perf_counter() - start, 3))
    print(f"  report ({model}, {len(groups)} incidents): {times}", flush=True)
    return {"model": model, "incidents": len(groups), "report_s": times}


def add_report_runs(out: Path, repeats: int) -> None:
    """Time more report calls and add them to the saved ones, so one slow API spell can't set the median."""
    results = json.loads((out / "bench.json").read_text())
    for clip in [c for c in CLIPS if c.name in results["clips"]]:
        print(clip.name, flush=True)
        source = fetch(clip, Path("samples/bench"))
        meta = ingest.probe(source)
        with tempfile.TemporaryDirectory() as tmp:
            events = run_sampling(ingest.transcode(source, Path(tmp) / "normalised.mp4"), "hybrid")["events"]
        data = results["clips"][clip.name]
        data["source"] = meta.to_dict()
        new = bench_report(events, meta.duration_s, repeats)
        old = data.get("report", {"model": new["model"], "report_s": []})
        if old["model"] != new["model"]:
            raise SystemExit(
                f"Saved timings are for {old['model']}, not {new['model']}; run the full benchmark instead"
            )
        data["report"] = new | {"report_s": old["report_s"] + new["report_s"]}
    save(results, out)


def save(results: dict, out: Path) -> None:
    (out / "bench.json").write_text(json.dumps(results, indent=2) + "\n")
    render(results, out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--clip", choices=[c.name for c in CLIPS], action="append", help="only this clip (repeatable)")
    parser.add_argument("--rest", type=float, default=15, help="seconds to cool down before each heavy run")
    parser.add_argument("--skip-report", action="store_true", help="don't call the LLM")
    parser.add_argument("--report-only", action="store_true", help="only add report-stage timings")
    parser.add_argument("--out", type=Path, default=RESULTS)
    args = parser.parse_args()
    load_dotenv()
    if not args.skip_report:
        report.check_credentials()
    if args.report_only:
        add_report_runs(args.out, args.repeats)
        return

    gpu = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else None
    results = {
        "date": date.today().isoformat(),
        "repeats": args.repeats,
        "rest_s": args.rest,
        "gpu": gpu,
        "machine": machine(),
        "clips": {},
    }
    hybrid_events: dict[str, list[dict]] = {}  # input for the report stage
    with tempfile.TemporaryDirectory() as tmp:
        for clip in [c for c in CLIPS if not args.clip or c.name in args.clip]:
            print(clip.name, flush=True)
            source = fetch(clip, Path("samples/bench"))
            ingest_s = []
            for _ in range(args.repeats):
                start = time.perf_counter()
                meta = ingest.probe(source)
                video = ingest.transcode(source, Path(tmp) / clip.name / "normalised.mp4")
                ingest_s.append(round(time.perf_counter() - start, 3))
            data = bench_clip(clip, video, args.repeats, gpu, args.rest)
            hybrid_events[clip.name] = data.pop("hybrid_events")
            results["clips"][clip.name] = data | {"source": meta.to_dict(), "ingest_s": ingest_s}
    args.out.mkdir(parents=True, exist_ok=True)
    save(results, args.out)  # before any API call, so a failed call can't lose the local timings
    if not args.skip_report:
        for name, data in results["clips"].items():
            print(name, flush=True)
            data["report"] = bench_report(hybrid_events[name], data["source"]["duration_s"], args.repeats)
        save(results, args.out)
    print(f"Wrote {args.out}/bench.json, RESULTS.md and speed_vs_recall.png")


if __name__ == "__main__":
    main()
