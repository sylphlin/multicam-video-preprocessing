"""
Automatic Camera Subject Framing & Eyeline Calibration Module (camera_framing.py).
Samples representative high-resolution keyframes from each camera angle and uses
Vertex AI Gemini structured JSON output (zero additional local CV dependencies)
to detect:
  - subject_center_x : normalized horizontal center of the primary speaker (0.0..1.0)
  - facing_direction : 'right', 'left', or 'center'
  - shot_type        : 'single', 'two_shot', or 'wide'

Saves and loads `<output_dir>/camera_framing.json` for shared use across Stage 2
(prompt enrichment & eyeline verification), Stage 3A (FCP7 XML Crop/Motion), and
Stage 3B (FFmpeg split-screen rendering).
"""

import json
import os
import re
import statistics
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

try:
    from .video_composer import compute_grid_spec
    from .time_utils import ensure_ffmpeg_in_path
except ImportError:
    try:
        from modules.video_composer import compute_grid_spec
        from modules.time_utils import ensure_ffmpeg_in_path
    except ImportError:
        from scripts.modules.video_composer import compute_grid_spec
        from scripts.modules.time_utils import ensure_ffmpeg_in_path


FRAMING_FILENAME = "camera_framing.json"
FRAMING_SCHEMA_VERSION = 1

_VALID_FACING = ("right", "left", "center")
_VALID_SHOT_TYPES = ("single", "two_shot", "wide")


def _natural_sort_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s))]


def discover_synced_camera_masters(media_dir: Optional[str]) -> Dict[str, str]:
    """
    Discover synchronized camera master files (*_synced.mp4) in media_dir,
    returning an ordered dict mapping 'CAM1' -> path, 'CAM2' -> path, etc.
    """
    if not media_dir or not os.path.isdir(media_dir):
        return {}

    all_files = sorted(os.listdir(media_dir))
    synced = [
        os.path.join(media_dir, f)
        for f in all_files
        if f.lower().endswith((".mp4", ".mov", ".mkv", ".m4v"))
        and "synced" in f.lower()
        and "merged" not in f.lower()
        and "final" not in f.lower()
        and "seg_" not in f.lower()
        and "_agentic_opt" not in f.lower()
    ]
    if not synced:
        return {}

    synced.sort(key=lambda p: _natural_sort_key(os.path.basename(p)))
    return {f"CAM{idx}": path for idx, path in enumerate(synced, start=1)}


def _probe_video_meta(video_path: str) -> Tuple[float, int, int]:
    """Return (duration_sec, width, height) for a local video via ffprobe."""
    if not video_path or not os.path.isfile(video_path):
        return 0.0, 0, 0
    ensure_ffmpeg_in_path()
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration",
            "-of", "json",
            video_path,
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if res.returncode != 0 or not res.stdout.strip():
            return 0.0, 0, 0
        payload = json.loads(res.stdout)
        dur = float((payload.get("format") or {}).get("duration") or 0.0)
        streams = payload.get("streams") or []
        w = int(streams[0].get("width") or 0) if streams else 0
        h = int(streams[0].get("height") or 0) if streams else 0
        return dur, w, h
    except Exception:
        return 0.0, 0, 0


def compute_sample_timestamps(duration_sec: float, num_samples: int = 3) -> List[float]:
    """
    Pick representative timestamps in the body of the recording, avoiding head/tail pre-roll.
    """
    dur = max(0.0, float(duration_sec))
    if dur <= 2.0:
        return [round(dur * 0.5, 2)]
    if num_samples <= 1 or dur < 12.0:
        return [round(dur * 0.5, 2)]

    # Sample evenly across 25%..75% of the video to avoid countdown/setup/pack-up clutter
    ratios = [0.25 + (0.50 * i / float(num_samples - 1)) for i in range(num_samples)]
    return [round(dur * r, 2) for r in ratios]


def extract_camera_keyframes(
    camera_files: Dict[str, str],
    out_dir: str,
    num_samples: int = 3,
    max_width: int = 960,
) -> Dict[str, List[str]]:
    """
    Extract representative JPEG keyframes per camera from synced masters into out_dir.
    Returns mapping: {'CAM1': [jpg1, jpg2, ...], ...}.
    """
    extracted: Dict[str, List[str]] = {}
    if not camera_files:
        return extracted

    first_path = next(iter(camera_files.values()))
    dur, _, _ = _probe_video_meta(first_path)
    timestamps = compute_sample_timestamps(dur, num_samples=num_samples)

    for cam_name, video_path in camera_files.items():
        if not os.path.isfile(video_path):
            continue
        cam_imgs: List[str] = []
        for idx, ts in enumerate(timestamps, start=1):
            img_path = os.path.join(out_dir, f"{cam_name}_s{idx}.jpg")
            cmd = [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{ts:.3f}",
                "-i", video_path,
                "-frames:v", "1",
                "-vf", f"scale='min({max_width},iw)':-2",
                "-q:v", "3",
                img_path,
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0 and os.path.isfile(img_path) and os.path.getsize(img_path) > 0:
                cam_imgs.append(img_path)
        if cam_imgs:
            extracted[cam_name] = cam_imgs

    return extracted


def extract_keyframes_from_grid_video(
    grid_video_path: str,
    num_cameras: int,
    out_dir: str,
    num_samples: int = 3,
) -> Dict[str, List[str]]:
    """
    Fallback keyframe extractor when only multicam_merged_full.mp4 is available.
    Slices individual camera cells from the composite grid using compute_grid_spec().
    """
    extracted: Dict[str, List[str]] = {}
    if not grid_video_path or not os.path.isfile(grid_video_path) or num_cameras < 2:
        return extracted

    dur, gw, gh = _probe_video_meta(grid_video_path)
    if gw <= 0 or gh <= 0:
        return extracted

    spec = compute_grid_spec(num_cameras)
    cols = spec["cols"]
    rows = spec["rows"]
    cell_w = gw // cols
    cell_h = gh // rows
    if cell_w < 64 or cell_h < 64:
        return extracted

    timestamps = compute_sample_timestamps(dur, num_samples=num_samples)
    for cam_idx in range(num_cameras):
        cam_name = f"CAM{cam_idx + 1}"
        c = cam_idx % cols
        r = cam_idx // cols
        x0 = c * cell_w
        y0 = r * cell_h
        cam_imgs: List[str] = []
        for s_idx, ts in enumerate(timestamps, start=1):
            img_path = os.path.join(out_dir, f"{cam_name}_grid_s{s_idx}.jpg")
            cmd = [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{ts:.3f}",
                "-i", grid_video_path,
                "-frames:v", "1",
                "-vf", f"crop={cell_w}:{cell_h}:{x0}:{y0}",
                "-q:v", "3",
                img_path,
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0 and os.path.isfile(img_path) and os.path.getsize(img_path) > 0:
                cam_imgs.append(img_path)
        if cam_imgs:
            extracted[cam_name] = cam_imgs

    return extracted


def infer_num_cameras_from_dir(media_dir: Optional[str], grid_video_path: Optional[str] = None) -> int:
    """Infer camera count from synced masters, multicam_sync.json, or grid canvas aspect ratio."""
    masters = discover_synced_camera_masters(media_dir)
    if masters:
        return len(masters)

    if media_dir:
        sync_json = os.path.join(media_dir, "multicam_sync.json")
        if os.path.isfile(sync_json):
            try:
                with open(sync_json, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                cams = meta.get("cameras") or []
                if len(cams) >= 2:
                    return len(cams)
            except Exception:
                pass

    if grid_video_path and os.path.isfile(grid_video_path):
        _, gw, gh = _probe_video_meta(grid_video_path)
        if gw > 0 and gh > 0:
            ratio = gw / float(gh)
            # 2 cams -> 1920x540 (3.55), 5-6 cams -> 1920x720 (2.66), 3-4 cams -> 1920x1080 (1.77)
            if ratio >= 3.0:
                return 2
    return 0


def parse_framing_model_response(raw_text: str, expected_cameras: List[str]) -> Dict[str, dict]:
    """
    Parse and sanitize Gemini JSON output into normalized per-camera framing metadata.
    Supports both direct per-camera values and list-of-samples median aggregation.
    """
    if not raw_text:
        return {}

    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*\n(.*?)\n```", cleaned, re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        brace_match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not brace_match:
            return {}
        try:
            parsed = json.loads(brace_match.group(0))
        except json.JSONDecodeError:
            return {}

    cam_block = parsed.get("cameras") if isinstance(parsed, dict) and isinstance(parsed.get("cameras"), dict) else parsed
    if not isinstance(cam_block, dict):
        return {}

    lookup_upper = {str(k).strip().upper(): v for k, v in cam_block.items()}
    result: Dict[str, dict] = {}

    for cam in expected_cameras:
        entry = lookup_upper.get(cam.upper())
        if not isinstance(entry, dict):
            continue

        # Support either scalar subject_center_x or list of sample_x values
        cx_val = 0.5
        if isinstance(entry.get("sample_center_x"), list) and entry["sample_center_x"]:
            nums = []
            for v in entry["sample_center_x"]:
                try:
                    f = float(v)
                    if f > 1.0 and f <= 1000.0:
                        f = f / 1000.0
                    nums.append(max(0.0, min(1.0, f)))
                except (TypeError, ValueError):
                    continue
            if nums:
                cx_val = statistics.median(nums)
        elif entry.get("subject_center_x") is not None:
            try:
                f = float(entry["subject_center_x"])
                if f > 1.0 and f <= 1000.0:
                    f = f / 1000.0
                cx_val = max(0.0, min(1.0, f))
            except (TypeError, ValueError):
                cx_val = 0.5

        facing_raw = str(entry.get("facing_direction") or "center").strip().lower()
        if facing_raw not in _VALID_FACING:
            if "right" in facing_raw:
                facing_raw = "right"
            elif "left" in facing_raw:
                facing_raw = "left"
            else:
                facing_raw = "center"

        shot_raw = str(entry.get("shot_type") or "single").strip().lower()
        if shot_raw not in _VALID_SHOT_TYPES:
            if "two" in shot_raw or "dual" in shot_raw:
                shot_raw = "two_shot"
            elif "wide" in shot_raw or "group" in shot_raw:
                shot_raw = "wide"
            else:
                shot_raw = "single"

        try:
            conf = max(0.0, min(1.0, float(entry.get("confidence", 0.85))))
        except (TypeError, ValueError):
            conf = 0.85

        result[cam] = {
            "subject_center_x": round(cx_val, 4),
            "facing_direction": facing_raw,
            "shot_type": shot_raw,
            "confidence": round(conf, 3),
        }

    return result


def analyze_camera_keyframes_with_gemini(
    keyframes_by_cam: Dict[str, List[str]],
    client,
    model: str = "gemini-4-hydrogen",
) -> Dict[str, dict]:
    """
    Call Vertex AI Gemini Vision with sampled JPEG keyframes for all cameras in one
    lightweight structured JSON call to measure subject_center_x, facing_direction,
    and shot_type.
    """
    from google.genai import types

    if not keyframes_by_cam:
        return {}

    expected_cameras = list(keyframes_by_cam.keys())
    contents: List[object] = [
        (
            "You are a broadcast cinematography framing analyzer.\n"
            "You will receive representative video frames for each camera angle (CAM1, CAM2, ...).\n"
            "For EACH camera angle, analyze all its provided frames together and return a JSON object "
            "with exact schema:\n"
            "{\n"
            '  "cameras": {\n'
            '    "CAM1": {\n'
            '      "subject_center_x": 0.36,\n'
            '      "sample_center_x": [0.35, 0.36, 0.37],\n'
            '      "facing_direction": "right",\n'
            '      "shot_type": "single",\n'
            '      "confidence": 0.95\n'
            "    }\n"
            "  }\n"
            "}\n\n"
            "Definitions:\n"
            "- subject_center_x: normalized horizontal center (0.0 = left edge, 0.5 = center, 1.0 = right edge) "
            "of the primary speaker's face and upper body so a 50%-width vertical crop centered at this X "
            "frames the person cleanly without clipping their face or shoulders. Use 0.5 if two_shot/wide.\n"
            "- sample_center_x: list of per-frame subject_center_x measurements.\n"
            '- facing_direction: direction the primary speaker is looking/oriented in the frame: '
            '"right" (looking toward the right side of the image), "left" (looking toward the left side), '
            'or "center" (looking straight at camera, or a multi-person two_shot/wide shot).\n'
            '- shot_type: "single" (one primary person), "two_shot" (two people clearly visible in conversation), '
            'or "wide" (3+ people or wide room shot).\n'
            "- Return valid JSON only."
        )
    ]

    for cam_name, img_paths in keyframes_by_cam.items():
        contents.append(f"=== Camera: {cam_name} ({len(img_paths)} frames) ===")
        for idx, img_path in enumerate(img_paths, start=1):
            with open(img_path, "rb") as f:
                img_bytes = f.read()
            contents.append(f"{cam_name} sample {idx}:")
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

    is_gemini_4 = "gemini-4" in str(model).lower()
    cfg_kwargs = {
        "max_output_tokens": 2048,
        "response_mime_type": "application/json",
    }
    if is_gemini_4:
        if hasattr(types, "ThinkingConfig"):
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="low")
    else:
        cfg_kwargs["temperature"] = 0.0
        if hasattr(types, "ThinkingConfig"):
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
    if hasattr(types, "AutomaticFunctionCallingConfig"):
        cfg_kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(disable=True)

    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )

    raw_text = ""
    candidates = getattr(response, "candidates", None)
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) if content else None
        if parts:
            visible = [
                getattr(p, "text", "")
                for p in parts
                if isinstance(getattr(p, "text", None), str)
                and getattr(p, "text", "")
                and getattr(p, "thought", False) is not True
            ]
            if visible:
                raw_text = "\n".join(visible).strip()
    if not raw_text:
        raw_text = getattr(response, "text", "") or ""

    return parse_framing_model_response(raw_text, expected_cameras)


def calibrate_camera_framing(
    media_dir: Optional[str],
    client,
    output_path: Optional[str] = None,
    grid_video_path: Optional[str] = None,
    model: str = "gemini-4-hydrogen",
    num_samples: int = 3,
    known_cameras: Optional[List[str]] = None,
) -> Dict[str, object]:
    """
    End-to-end framing calibration:
      1. Discover synced camera masters in media_dir (or fall back to grid cells).
      2. Extract sampled high-res keyframes into a temporary directory.
      3. Run Vertex AI Gemini structured framing analysis.
      4. Save camera_framing.json if output_path is specified.
    """
    masters = discover_synced_camera_masters(media_dir)
    source_mode = "synced_masters"

    with tempfile.TemporaryDirectory(prefix="cam_framing_") as tmp_dir:
        if masters:
            keyframes = extract_camera_keyframes(masters, tmp_dir, num_samples=num_samples)
        else:
            source_mode = "grid_cells"
            num_cams = len(known_cameras) if known_cameras else infer_num_cameras_from_dir(media_dir, grid_video_path)
            keyframes = extract_keyframes_from_grid_video(
                grid_video_path or "", num_cameras=num_cams, out_dir=tmp_dir, num_samples=num_samples
            )

        if not keyframes:
            return {}

        cam_results = analyze_camera_keyframes_with_gemini(keyframes, client=client, model=model)
        if not cam_results:
            return {}

        for cam_name, info in cam_results.items():
            info["samples"] = len(keyframes.get(cam_name, []))
            if cam_name in masters:
                info["source_file"] = os.path.basename(masters[cam_name])

    payload: Dict[str, object] = {
        "version": FRAMING_SCHEMA_VERSION,
        "model": model,
        "source_mode": source_mode,
        "cameras": cam_results,
    }
    if output_path:
        save_camera_framing(payload, output_path)
    return payload


def save_camera_framing(payload: Dict[str, object], output_path: str) -> str:
    """Write camera framing metadata to JSON file."""
    parent = os.path.dirname(os.path.abspath(output_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return output_path


def load_camera_framing(path_or_dir: Optional[str]) -> Dict[str, object]:
    """
    Load camera_framing.json from an explicit file path or directory.
    Returns {} cleanly if missing or unreadable.
    """
    if not path_or_dir:
        return {}
    candidate = path_or_dir
    if os.path.isdir(candidate):
        candidate = os.path.join(candidate, FRAMING_FILENAME)
    if not os.path.isfile(candidate):
        return {}
    try:
        with open(candidate, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def format_framing_prompt_context(framing_data: Optional[Dict[str, object]]) -> str:
    """
    Format calibrated camera framing metadata as a concise Traditional Chinese
    reference block to inject into Stage 2's EDL prompt.
    """
    if not framing_data or not isinstance(framing_data.get("cameras"), dict):
        return ""
    cameras = framing_data["cameras"]
    if not cameras:
        return ""

    facing_labels = {
        "right": "朝右 (→，適合作為分割畫面左格)",
        "left": "朝左 (←，適合作為分割畫面右格)",
        "center": "正面 / 中央",
    }
    shot_labels = {
        "single": "單人鏡頭",
        "two_shot": "實體雙人全景 (Two-Shot)",
        "wide": "廣角全景 (Wide)",
    }

    lines = [
        "### 各機位視覺構圖與視線朝向校準參考（系統自動偵測）：",
        "以下為各機位高解析影格校準結果，請在輸出 `SPLIT:LEFT+RIGHT` 與判斷是否已有實體雙人全景時作為優先依據：",
    ]
    for cam_name in sorted(cameras.keys(), key=_natural_sort_key):
        info = cameras[cam_name]
        if not isinstance(info, dict):
            continue
        shot_txt = shot_labels.get(str(info.get("shot_type", "single")), "單人鏡頭")
        facing_txt = facing_labels.get(str(info.get("facing_direction", "center")), "正面 / 中央")
        cx = info.get("subject_center_x", 0.5)
        lines.append(f"- **{cam_name}**: {shot_txt} | 視線朝向：{facing_txt} | 人物水平中心：`{cx:.2f}`")

    return "\n".join(lines)
