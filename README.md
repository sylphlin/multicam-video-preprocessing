# Multi-Camera Video Pipeline & AI Editing Suite

[![Google GenAI SDK](https://img.shields.io/badge/Google%20GenAI%20SDK-v2.0+-4285F4.svg)](https://github.com/googleapis/python-genai)
[![Gemini 4 Hydrogen](https://img.shields.io/badge/Gemini%204-Hydrogen-yellow.svg)](https://cloud.google.com/vertex-ai)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-EBU%20R128-red.svg)](https://ffmpeg.org/)

[English (en)](README.md) | [繁體中文 (zh-TW)](README.zh-TW.md) | [简体中文 (zh-CN)](README.zh-CN.md) | [日本語 (ja)](README.ja.md) | [한국어 (ko)](README.ko.md)

---

> [!IMPORTANT]
> **Google Antigravity Native Plugin & Workflow Suite**  
> This toolkit provides a 3-stage multi-camera preprocessing and AI rough-cut workflow for **Google Antigravity** (powered by **Vertex AI Gemini 4 Hydrogen**, `gemini-4-hydrogen`) and professional NLE systems (**DaVinci Resolve**, **Adobe Premiere Pro**, and **Final Cut Pro**).

---

**Multi-Camera Video Pipeline & AI Editing Suite** synchronizes 2 to 6 camera angles, normalizes broadcast loudness, generates AI rough-cut timelines, and renders multi-camera preview videos. Instruct the Antigravity Agent in natural language to execute the complete multi-camera workflow.

---

## Installation & Google Cloud Setup (`setup.sh`)

This project complies with [Agent Plugins 1.0](https://agent-plugins.org/) and runs on **Google Cloud Vertex AI (ADC)** and **Cloud Storage (GCS)** with zero API key files.

### Step 1 — Install the Antigravity Plugin

```bash
agy plugin install https://github.com/sylphlin/multicam-video-preprocessing
```

### Step 2 — Install Python and Media Dependencies

Install `requirements.txt`. When system FFmpeg is absent, `static-ffmpeg` provides cross-platform `ffmpeg` and `ffprobe` binaries. When native FFmpeg is installed, the pipeline preserves system FFmpeg and hardware acceleration (`h264_videotoolbox`).

```bash
pip install -r ~/.gemini/config/plugins/multicam-video-preprocessing/requirements.txt
```

### Step 3 — Authenticate ADC and Provision Google Cloud Resources (`setup.sh`)

Authenticate Application Default Credentials and run `setup.sh`. This script provisions the GCS bucket, configures two-tier lifecycle rules (`raw/`: 2 days; deliverables: 15 days), binds IAM permissions, and generates `.env`:

```bash
gcloud auth application-default login
cd ~/.gemini/config/plugins/multicam-video-preprocessing
chmod +x setup.sh
./setup.sh --project YOUR_GCP_PROJECT_ID
```

### Directory Structure (Agent Plugins 1.0 Specification)
```text
multicam-video-preprocessing/
├── plugin.json                                           # Antigravity plugin manifest
├── assets/
│   └── logo.svg                                          # Plugin vector icon
├── requirements.txt                                      # Python & cross-platform static-ffmpeg dependencies
├── rules/
│   └── AGENTS.md                                         # Packaged client execution invariants (<PLUGIN_ROOT> direct CLI & fail-fast)
├── .agents/
│   └── rules/
│       └── DEVELOPMENT.md                                # Workspace & engineering development rules (Part I & Part II)
├── skills/
│   └── multicam-video-preprocessing/                     # Canonical Skill Bundle (Single Source of Truth)
│       ├── SKILL.md                                      # Antigravity skill manifest and 3-stage gated runbook
│       ├── scripts/                                      # Canonical execution scripts & modules (SSOT)
│       │   ├── multicam_pipeline.py                      # Stage 1: MFCC sync, -14 LUFS norm, synced masters, grid merge
│       │   ├── generate_edl.py                           # Stage 2: Framing calibration, Vertex AI Gemini 4 Hydrogen EDL & smart segmentation
│       │   ├── export_fcp7_xml.py                        # Stage 3A: FCP7 XML timeline export with native V1+V2 split-screen filters (Primary)
│       │   ├── edl_to_video.py                           # Stage 3B: Hardware video rendering with on-demand split-screen (Secondary)
│       │   └── modules/                                  # Acoustic, video, framing, split layout, segmenter, validator, and GCP/Vertex AI modules
│       └── assets/                                       # Canonical prompt templates (SSOT)
│           └── edl_interview_template.md                 # Gemini multimodal interview rough-cut & dual-speaker split rules
├── setup.sh                                              # Native gcloud setup script (GCS, Lifecycle, IAM, .env)
├── .env.example                                          # Vertex AI (ADC) and GCS configuration template
└── tests/                                                # Offline unit test suite (69 tests)
```

---

## End-to-End 3-Stage Workflow Architecture

```mermaid
flowchart TD
    classDef inputStyle fill:#2D3748,stroke:#4A5568,stroke-width:2px,color:#fff;
    classDef stage1Style fill:#2B6CB0,stroke:#2C5282,stroke-width:2px,color:#fff;
    classDef stage2Style fill:#319795,stroke:#285E61,stroke-width:2px,color:#fff;
    classDef stage3Style fill:#6B46C1,stroke:#553C9A,stroke-width:2px,color:#fff;
    classDef artifactStyle fill:#D69E2E,stroke:#B7791F,stroke-width:2px,color:#fff;
    classDef outputStyle fill:#276749,stroke:#1C4532,stroke-width:2px,color:#fff;

    subgraph Inputs["Input Multi-Camera Sources"]
        A["Raw Camera Footage (CAM1, CAM2 .. CAM6)<br/>(Local Files or Google Drive Folder)"]:::inputStyle
    end

    subgraph S1["Stage 1: Multicam Preprocessing & Synchronization"]
        S1_1["1.1 MFCC Acoustic Alignment & Subframe Refinement (<0.125 ms)"]:::stage1Style
        S1_2["1.2 EBU R128 Two-Pass Loudness Normalization (-14 LUFS)"]:::stage1Style
        S1_3["Deliverable / Master: Full Synced Camera Masters<br/>(CAM1_synced.mp4 .. CAMn_synced.mp4)"]:::outputStyle
        S1_4["Artifact: Multi-in-One Full Grid Video<br/>(multicam_merged_full.mp4, 10 fps / 1s GOP)"]:::artifactStyle
        S1_1 --> S1_2
        S1_2 --> S1_3
        S1_3 --> S1_4
    end

    subgraph S2["Stage 2: Gemini 4 Hydrogen Multimodal Video Rough-Cut"]
        S2_1["2.1 Silence-Aware Smart Segmentation (30-40 min) & Parallel Inference<br/>(gemini-4-hydrogen, 1M Context / 65,536 Max Output, MEDIA_RESOLUTION_LOW + Dynamic Thinking Level)"]:::stage2Style
        S2_2["2.2 8-Check Deterministic EDL Semantic Validator<br/>(6 ERROR + 2 WARN Checks)"]:::stage2Style
        EDL["Artifact: Unified EDL & Audit Report<br/>(edl_full.csv + edl_full_report.md)"]:::artifactStyle
        S2_1 --> S2_2
        S2_2 --> EDL
    end

    subgraph S3A["Stage 3A (Primary 90%): NLE XML Timeline"]
        S3A_ACT["3A. Export FCP7 XML Timeline<br/>(1:1 Synced Master Linking & NTSC / Drop-Frame)"]:::stage3Style
        XML["Deliverable: final_cut_full.xml<br/>(DaVinci Resolve / Premiere Pro / Final Cut Pro)"]:::outputStyle
        S3A_ACT --> XML
    end

    subgraph S3B["Stage 3B (Secondary 10%): Direct Video Render"]
        S3B_ACT["3B. Single-Pass Hardware Video Render<br/>(VideoToolbox / libx264)"]:::stage3Style
        MP4["Deliverable: final_cut_full.mp4<br/>(Rendered Full Rough-Cut Video)"]:::outputStyle
        S3B_ACT --> MP4
    end

    A --> S1_1
    S1_4 --> S2_1
    S1_3 --> S3A_ACT
    EDL --> S3A_ACT
    S1_3 --> S3B_ACT
    EDL --> S3B_ACT
```

---

## Antigravity Usage & Scenarios

Interact with the Agent in Antigravity using two methods:
1. **Concise Slash + Mention (`/skill` + `@file`)**: Select `/multicam-video-preprocessing` and attach your camera files or Google Drive folder link.
2. **Natural Language Prompt**: Describe your multi-camera synchronization and editing goals in plain language and attach `@` files or cloud links.

### Scenario 1: Export NLE XML Timeline (Recommended Primary Workflow)
- **Use Case**: Import AI rough-cut camera decisions into DaVinci Resolve, Adobe Premiere Pro, or Final Cut Pro for fine editing and color grading.
- **Mode A (`/ + @` Concise Command)**:
  ```text
  /multicam-video-preprocessing CAM1: @CAM1.mp4, CAM2: @CAM2.mp4
  ```
- **Mode B (Natural Language Prompt)**:
  ```text
  Synchronize @CAM1.mp4 and @CAM2.mp4, normalize loudness to -14 LUFS, and export an FCP7 XML rough-cut timeline for DaVinci Resolve.
  ```
- **Deliverables**:
  1. `final_cut_full.xml` (Timeline with camera cut points and reason markers).
  2. `CAM1_synced.mp4`, `CAM2_synced.mp4` (Time-aligned and `-14 LUFS` normalized camera masters).
- **Import into DaVinci Resolve**:
  1. Open DaVinci Resolve and create a new project.
  2. Drag `output/CAM1_synced.mp4` and `output/CAM2_synced.mp4` into the **Media Pool**.
  3. Select **File -> Import -> Timeline...** (`Cmd + Shift + I`) and choose `final_cut_full.xml`.

### Scenario 2: Direct Video Render
- **Use Case**: Render a finished MP4 rough-cut video without opening an NLE.
- **Mode A (`/ + @` Concise Command)**:
  ```text
  /multicam-video-preprocessing CAM1: @CAM1.mp4, CAM2: @CAM2.mp4, Output: Render MP4
  ```
- **Mode B (Natural Language Prompt)**:
  ```text
  Rough-cut @CAM1.mp4 and @CAM2.mp4 and render final_cut_full.mp4 directly.
  ```
- **Deliverables**:
  1. `final_cut_full.mp4` (Single-pass hardware-rendered full video).
  2. `edl_full.csv` and `edl_full_report.md` (Camera switching decisions and semantic validation report).

### Scenario 3: Multi-Camera Rough-Cut from a Google Drive Folder
- **Use Case**: Process all camera angles in a shared Google Drive folder with automatic `md5Checksum` cache verification.
- **Mode A (`/ + @` Concise Command)**:
  ```text
  /multicam-video-preprocessing Folder: https://drive.google.com/drive/folders/FOLDER_ID
  ```
- **Mode B (Natural Language Prompt)**:
  ```text
  Download the multi-camera footage from https://drive.google.com/drive/folders/FOLDER_ID, synchronize and normalize the audio, and generate an FCP7 XML timeline.
  ```
- **Deliverables**:
  1. `CAM1_synced.mp4` .. `CAMn_synced.mp4` (Synchronized and loudness-normalized masters).
  2. `edl_full.csv`, `edl_full_report.md`, and `final_cut_full.xml`.

---

## Detailed Pipeline Stages

### Stage 1: Multicam Synchronization & Preprocessing

1. **MFCC Acoustic Alignment & Subframe Refinement (`<0.125 ms`)**:
   - **MFCC Correlation**: Compares Mel-Frequency Cepstral Coefficient envelopes across camera tracks. This reduces FFT memory usage by 97.7% and aligns 1-hour recordings in under 0.3 seconds.
   - **3-Tier Fallback Ladder**:
     1. *Fast MFCC Scan*: Scans the first 120 seconds. Completes immediately if the BBC confidence score $Z \ge 12.0$.
     2. *Full MFCC Scan*: Scans the full duration if $Z < 12.0$.
     3. *Raw Waveform Fallback*: Runs full-length 1D FFT cross-correlation if $Z < 7.0$.
   - **Subframe Refinement (`0.125 ms`)**: Searches a $\pm 32\text{ ms}$ window around the highest-energy 5-second speech segment to lock alignment to a single audio sample at 8 kHz.
2. **EBU R128 (`-14 LUFS`) Two-Pass Linear Loudness Normalization**:
   - **Pass 1**: Measures Integrated Loudness (`I`), Loudness Range (`LRA = 11.0 LU`), and True Peak (`TP = -1.5 dBTP`).
   - **Pass 2**: Applies linear gain (`linear=true`) to lock integrated loudness at `-14.0 LUFS` without dynamic pumping or peak clipping.
3. **Frame-Accurate Synchronized Masters (`CAM*_synced.mp4`)**:
   - Re-encodes camera masters at `20 Mbps` using hardware acceleration (`h264_videotoolbox` on Apple Silicon or `libx264`) to eliminate keyframe drift.
4. **Full-Length Compact Grid Composition (`multicam_merged_full.mp4`)**:
   - Combines 2 to 6 synchronized cameras into one labeled canvas ($\le 1920 \times 1080$, each cell $\ge 640 \times 480$) at `10 fps`, `1.2 Mbps`, and 1-second GOP for fast lossless slicing and cloud scanning.

---

### Stage 2: Gemini 4 Hydrogen Multimodal Video Rough-Cut

1. **Pre-Roll and Countdown Removal**:
   - Removes clapperboards, mic checks, and on-set countdowns (`5, 4, 3, 2, 1`).
   - Verifies `[Global_Start_Time, Global_Start_Time + 2.0s]` to prevent countdown residue and trims post-interview chatter at `Global_End_Time`.
2. **Gemini 4 Hydrogen Standard Multimodal Inference**:
   - Defaults to model `gemini-4-hydrogen` (**Vertex AI Gemini 4 Hydrogen**), which provides a unified `1M` token context window with a `65,536` `max_output_tokens` cap across thinking and output tokens.
   - Runs Standard Multimodal mode (`MEDIA_RESOLUTION_LOW`) with a dynamic `thinking_level` (`low`, `medium`, or `high` mapped from video duration via `resolve_thinking_level`) and omits `temperature` for Gemini 4 compatibility.
3. **Silence-Aware Smart Segmentation (`30–40 min` Windows)**:
   - Processes videos up to 40 minutes (`2400s`) in one pass.
   - For videos longer than 40 minutes, `generate_edl.py` detects natural speech pauses (`ffmpeg silencedetect` and RMS energy minimum) and slices temporary chunks into `<output_dir>/_edl_chunks/`.
   - Runs parallel Vertex AI inference via `gs://<bucket>/raw/edl_chunks/`, stitches shifted timestamps into `edl_full.csv`, and deletes all temporary local and GCS chunks in `finally` blocks.
4. **Dual-Speaker Split-Screen & Automatic Subject/Eyeline Calibration (`SPLIT:LEFT+RIGHT`)**:
   - Samples high-resolution keyframes and calls Vertex AI Gemini structured JSON (zero extra local CV packages) to write `camera_framing.json` (`subject_center_x`, `facing_direction`, `shot_type`).
   - In the interview template, sustained simultaneous speech (`>= 2.5s`) or rapid back-and-forth banter selects a physical two-shot camera if present, or outputs `SPLIT:LEFT+RIGHT` otherwise (still filtering 1–2s brief interjections). Opposite-facing cameras are deterministically ordered face-to-face (`-> | <-`) without ever mirroring same-direction panelists.
5. **8-Check Deterministic EDL Semantic Validation**:
   - Validates `E_NO_ROWS`, `E_PARSE_TIME`, `E_NEGATIVE_DURATION`, `E_NON_MONOTONIC`, `E_OVERLAP`, `E_EMPTY_CAMERA`, `W_UNKNOWN_CAMERA`, and `W_GAP` across both single cameras and `SPLIT:LEFT+RIGHT` composites.
   - Writes `edl_full.csv` and `edl_full_report.md` to disk for review.

---

### Stage 3A: Export FCP7 XML Timeline

1. **Direct Synced Master Linking**: References `CAM1_synced.mp4`..`CAMn_synced.mp4` with 1:1 timecode mapping (`start == in`, `end == out`), or original raw footage via `--use-raw-media`.
2. **Native Dual-Track Split-Screen (`V1 + V2`)**: Emits standard FCP7 XML v4 `Basic Motion` and `Crop` filters (DaVinci Resolve primary, Premiere Pro compatible) aligned to `camera_framing.json` (`--split-style crop|fit`, `--split-gap 4`, `--camera-crop-x`). Single-camera EDLs remain single-track `V1`.
3. **NTSC Fractional FPS & Drop-Frame Support**: Supports `23.976`, `24`, `25`, `29.97`, `30`, `50`, `59.94`, and `60` fps, plus Drop-Frame (`DF`) timecode.

---

### Stage 3B: Single-Pass Video Rendering

Renders `final_cut_full.mp4` directly from the synchronized camera masters in one hardware-accelerated pass upon user request, composing `SPLIT:LEFT+RIGHT` intervals on demand with the exact same subject-centered crop and center divider geometry (`--split-style`, `--split-gap`, `--camera-crop-x`) as Stage 3A.

---

## Two-Tier GCS Bucket Lifecycle Policy (`gs://multicam-video-${PROJECT_ID}`)

| GCS Prefix (`matchesPrefix`) | Stored Objects | Retention (`age`) | Cleanup Mechanism |
| :--- | :--- | :--- | :--- |
| **`raw/`** | Staged grid video (`multicam_merged_full.mp4`) & temp chunks (`raw/edl_chunks/*`) | **2 Days (`age: 2`)** | Deletes `raw/edl_chunks/*` immediately in `finally` blocks; retains full staging media for 2 days for SHA-256 cache reuse. |
| **`output/`**, **`deliverables/`**, **`multicam_assets/`** | XML/CSV timelines, rendered videos, and reports | **15 Days (`age: 15`)** | Retains deliverables for 15 days for team review before automatic deletion. |

---

## License

This project uses the [MIT License](LICENSE).
