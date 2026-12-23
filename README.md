# CCTV Incident Summariser

[![CI](https://github.com/Hassan-GITHUB48/cctv-summariser/actions/workflows/ci.yml/badge.svg)](https://github.com/Hassan-GITHUB48/cctv-summariser/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Upload CCTV-style footage and get a timestamped, severity-scored incident report. Smart frame sampling makes the detection step about 15x faster than checking every frame.**

> 🎬 _Demo GIF coming soon._
<!-- Demo: save the recording as docs/demo.gif, then replace the line above with:
![Uploading a clip and reading the incident report](docs/demo.gif) -->

**Stack:** Python · FastAPI · FFmpeg · PySceneDetect · OpenCV · YOLOv8 · PostgreSQL · Claude API · React + TypeScript + Tailwind

## Problem

I work in the security industry on rotating shifts, including nights. When something
happens on site — an alarm, a report from a tenant, a gate found open — someone has to
go back through the footage to work out what actually happened and when. That usually
means scrubbing through recordings at speed, looking for a person or vehicle that might
only be on screen for a few seconds, and then writing it up by hand.

It's slow, it's easy to miss things when you're tired, and most of the footage is empty.
I wanted to see how much of that first pass could be
automated: find the moments worth looking at, and draft the incident report, so a guard
only has to review and confirm.

## Architecture

```mermaid
flowchart TD
    UI["React dashboard"] -->|"upload video"| API["FastAPI"]
    UI -.->|"poll status every second"| API
    API --> RUN["Background runner<br/>1 job at a time by default"]
    RUN --> S1

    subgraph PIPE["Pipeline"]
        S1["1. Ingest<br/>FFmpeg: H.264, 720p at most"] --> S2["2. Keyframes<br/>hybrid sampling"]
        S2 --> S3["3. Detect<br/>YOLOv8n: people and vehicles"]
        S3 --> R
        subgraph S4["4. Report"]
            R["Rules<br/>group incidents, set severity"] --> L["LLM<br/>writes the text"]
        end
    end

    PIPE --> DB[("PostgreSQL")]
    API <--> DB
```

| Stage | Code | What it does |
|---|---|---|
| 1. Ingest | [`ingest.py`](pipeline/ingest.py) | Reads the metadata with ffprobe, then converts to H.264 at 720p or less (never upscaled) |
| 2. Keyframes | [`keyframes.py`](pipeline/keyframes.py) | Hybrid sampling: scene cuts, plus a frame at least every 2 seconds |
| 3. Detect | [`detect.py`](pipeline/detect.py) | Runs YOLOv8n in batches of 8 to find people, cars, trucks, motorcycles and bicycles |
| 4. Report | [`incidents.py`](pipeline/incidents.py), [`report.py`](pipeline/report.py) | Rules build and score the incidents, then the LLM describes them |

### Rules decide severity first, then the LLM writes the text

**Rules** group detections into incidents and score each one from 1 to 5, so the same detections always give the same severity. The score starts at 1 and gains a point for each of these, up to 5:

- a person is present
- on scene for 30 seconds or more (and another point at 120 seconds)
- a group of 3 or more people
- after hours (22:00 to 06:00, when the recording start time is given)
- a person is still there when the footage ends

**The LLM** (`claude-sonnet-5-6`, structured output) then writes the summary and each incident's title, description and recommended action. It never sees the images, and it can't change severity, times or grouping. A reply that skips or invents an incident is rejected and retried once.

## Benchmarks

Three public clips on an Apple M4 MacBook Air, medians of 3 runs. **Recall is vs every-frame YOLO detections, not human labels:** it shows what sampling loses, not how accurate YOLO is.

| Sampling mode | Speed-up | Recall vs YOLO (visible 0.5s+) | Recall vs YOLO (visible 2s+) |
|---|---:|---:|---:|
| Scene cuts only | 28-62x | 4/76 (5%) | 4/51 (8%) |
| Every 2 seconds | 20-25x | 59/76 (78%) | 48/51 (94%) |
| **Hybrid (default)** | **14-15x** | **62/76 (82%)** | **49/51 (96%)** |
| Every frame | 1x | 76/76 (100%) | 51/51 (100%) |

![Processing time against recall for each clip, vs every-frame YOLO detections, not human labels](bench/results/speed_vs_recall.png)

_Recall in the chart is vs every-frame YOLO detections, not human labels._

- **Reading keyframes:** decoding forward instead of seeking to each frame is 2.2-5.2x faster, with byte-identical frames.
- **GPU (Apple MPS):** detection is 1.5-2.6x faster than on the CPU.
- **Several processes:** at most 1.17x faster once start-up is counted, and often slower.
- **LLM report:** 5.6-6.6s median, which is most of the end-to-end time.

**Limits**

- The sample is small: 3 short clips, 76 objects, one machine.
- The speed-up covers choosing frames and detection, not transcoding or the LLM report.
- Hybrid isn't shown to beat sampling every 2 seconds. The gap is within the luck of where samples land, and hybrid takes about 1.4-1.8x as long. It should help on footage with cuts, which I haven't tested.

Full results and method: [`bench/results/RESULTS.md`](bench/results/RESULTS.md). Reproduce them with `make bench` (about 20 minutes).

## How I built this

I designed the architecture and split the work into six phases, each on its own branch with its own pull request. I used Claude Code as a pair programmer, and I reviewed and tested every PR before merging it.

The key decisions:

- **Sampling:** I chose hybrid sampling after testing showed scene detection missed almost everything on fixed-camera footage.
- **Severity:** I made severity deterministic: rules decide severity, the LLM only writes the text.
- **Model:** I chose Sonnet over Opus for the report stage: half the API price ($2/$10 vs $4/$20 per million tokens as of Dec 2026), ~13% faster in our benchmark, with identical incidents.[^model]
- **Measurement:** I required medians over 3 runs instead of single timings.

[^model]: Sonnet 5.5 vs Opus 5.5 on one clip, medians of 3 runs ([data](bench/results/report_model_latency.json)). "Identical" means the same four incidents, with the same times and grouping. The models still set severity at that point, and they differed by one point on one incident; rules set it now. The project has since moved to Sonnet 5.6, at the same price. Prices are from [Anthropic's pricing page](https://platform.claude.com/docs/en/about-claude/pricing).

## Setup

You need Python 3.11, FFmpeg, Node.js, Docker (running) and an [Anthropic API key](https://platform.claude.com/). Each report is one small paid API call.

```bash
git clone https://github.com/Hassan-GITHUB48/cctv-summariser.git && cd cctv-summariser
make setup     # virtual environment, dependencies and a .env file
nano .env      # paste your key after ANTHROPIC_API_KEY=
make run       # Postgres and the API
make web       # the dashboard, in a second terminal
```

- **Dashboard:** http://localhost:5173
- **API docs:** http://localhost:8000/docs

To try the pipeline without an API key, skip the report: `.venv/bin/python -m pipeline.run your-clip.mp4 --no-report --no-db`

For development, `make test` runs the Python and web tests (no API key needed) and `make lint` runs the same lint checks as CI.

## What I'd do next

- **Measure real accuracy.** Recall is currently measured against YOLO running on every
  frame, not human labels. Next step is a small hand-labelled set of CCTV clips.
- **Test on footage with real scene cuts.** Hybrid sampling didn't beat plain 2-second
  sampling on fixed cameras; I'd like to see whether it pays off on PTZ or multi-view feeds.
- **Live streams, not just uploads.** Process RTSP camera feeds in near real time and
  flag incidents as they happen.
- **Scale the job queue.** Swap the in-process background threads for Celery or RQ so
  multiple workers can process several cameras at once.
- **Site-specific rules.** Let each site set its own after-hours window and restricted
  zones, so severity reflects that site's actual risk.

## Footage and credits

**Only public or synthetic footage is used in this project.** The benchmark clips are:

- **Parking lot** ([source](https://github.com/intel-iot-devkit/sample-videos/raw/master/person-bicycle-car-detection.mp4)) and **mostly empty room** ([source](https://github.com/intel-iot-devkit/sample-videos/raw/master/people-detection.mp4)): Intel IoT DevKit, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- **Busy street** ([source](https://upload.wikimedia.org/wikipedia/commons/7/70/Street_traffic.webm)): YouTube user "Editor" via Wikimedia Commons, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)
