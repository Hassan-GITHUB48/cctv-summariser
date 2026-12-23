# CCTV Incident Summariser

[![CI](https://github.com/Hassan-GITHUB48/cctv-summariser/actions/workflows/ci.yml/badge.svg)](https://github.com/Hassan-GITHUB48/cctv-summariser/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Upload CCTV-style footage and get a timestamped, severity-scored incident report, about 15x faster than running detection on every frame.**

> 🎬 _Demo GIF coming soon._
<!-- Demo: save the recording as docs/demo.gif, then replace the line above with:
![Uploading a clip and reading the incident report](docs/demo.gif) -->

**Stack:** Python · FastAPI · FFmpeg · PySceneDetect · OpenCV · YOLOv8 · PostgreSQL · Claude API · React + TypeScript + Tailwind

## Problem statement

> **TODO**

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
