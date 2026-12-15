#!/usr/bin/env python3
"""
EDL to Video Rendering CLI Tool (edl_to_video.py).
Converts Edit Decision Lists (EDL in CSV format, e.g. 1.csv) into final edited multi-camera videos.

Supported CSV Columns (Case-insensitive):
  - Start Time : Start_Time, Start, In, In_Point, From
  - End Time   : End_Time, End, Out, Out_Point, To
  - Camera     : Best_Camera, Camera, Cam, Source, Source_File, Clip, Angle
  - Reason/Rule: 剪輯規則, 剪輯原因, Rules, Reasons, Notes, Description

Usage Examples:
  # Example 1: Basic CSV EDL Rendering with Camera Mapping
  python3 scripts/edl_to_video.py \
    --edl edl_full.csv \
    --media-dir ./output/ \
    --camera-map "CAM1=CAM1_synced.mp4,CAM2=CAM2_synced.mp4" \
    --output ./output/final_cut_full.mp4

  # Example 2: Auto-detect Media Files in Directory
  python3 scripts/edl_to_video.py \
    --edl edl_full.csv \
    --media-dir ./output/ \
    --output ./output/final_cut_full.mp4
"""

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed


# Support internal modules
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from modules.edl_validator import (
        parse_edl_time_to_seconds,
        validate_edl_file,
        format_validation_report,
    )
    from modules.edl_layout import (
        DEFAULT_SPLIT_GAP_PX,
        DEFAULT_SPLIT_STYLE,
        SPLIT_LAYOUT,
        VALID_SPLIT_STYLES,
        build_split_ffmpeg_filter_complex,
        compute_split_geometry,
        parse_camera_crop_x_overrides,
        parse_camera_spec,
        resolve_camera_center_x,
    )
    from modules.camera_framing import FRAMING_FILENAME, load_camera_framing
    from modules.time_utils import format_seconds, ensure_ffmpeg_in_path
except ImportError:
    from scripts.modules.edl_validator import (
        parse_edl_time_to_seconds,
        validate_edl_file,
        format_validation_report,
    )
    from scripts.modules.edl_layout import (
        DEFAULT_SPLIT_GAP_PX,
        DEFAULT_SPLIT_STYLE,
        SPLIT_LAYOUT,
        VALID_SPLIT_STYLES,
        build_split_ffmpeg_filter_complex,
        compute_split_geometry,
        parse_camera_crop_x_overrides,
        parse_camera_spec,
        resolve_camera_center_x,
    )
    from scripts.modules.camera_framing import FRAMING_FILENAME, load_camera_framing
    from scripts.modules.time_utils import format_seconds, ensure_ffmpeg_in_path


def parse_camera_map(map_str):
    """
    Parse camera mapping string: "CAM1=path/to/c1.mp4,CAM2=path/to/c2.mp4" or JSON string.
    """
    if not map_str:
        return {}
    map_str = map_str.strip()
    if map_str.startswith("{") and map_str.endswith("}"):
        try:
            return json.loads(map_str)
        except json.JSONDecodeError:
            pass

    mapping = {}
    items = [item.strip() for item in map_str.split(",") if item.strip()]
    for item in items:
        if "=" in item:
            k, v = item.split("=", 1)
            mapping[k.strip().upper()] = v.strip()
            mapping[k.strip()] = v.strip()
        elif ":" in item:
            k, v = item.split(":", 1)
            mapping[k.strip().upper()] = v.strip()
            mapping[k.strip()] = v.strip()
    return mapping


def load_edl_csv(csv_path):
    """
    Parse EDL CSV file (e.g. 1.csv).
    Returns list of cut segment dictionaries:
      [
        {
          "index": 1,
          "start_sec": 38.5,
          "end_sec": 141.0,
          "camera": "CAM1",
          "rule": "[強制] 主要發話者鎖定",
          "reason": "主持人正式開場引言並介紹來賓背景與提問"
        }, ...
      ]
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"EDL CSV file not found: {csv_path}")

    segments = []
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        # Detect delimiter (comma or tab)
        sample = f.read(4096)
        f.seek(0)
        delimiter = "	" if "	" in sample and "," not in sample else ","
        reader = csv.reader(f, delimiter=delimiter)
        raw_rows = [row for row in reader if row and any(field.strip() for field in row)]

    if not raw_rows:
        return []

    # Map column indices from header
    header = [h.strip().lower() for h in raw_rows[0]]
    start_col = -1
    end_col = -1
    cam_col = -1
    rule_col = -1
    reason_col = -1

    for i, col_name in enumerate(header):
        if col_name in ("start_time", "start", "in", "start_sec", "in_point", "from"):
            start_col = i
        elif col_name in ("end_time", "end", "out", "end_sec", "out_point", "to"):
            end_col = i
        elif col_name in ("best_camera", "camera", "cam", "source", "source_file", "clip", "angle", "source_camera"):
            cam_col = i
        elif col_name in ("剪輯規則", "rule", "rules", "rule_type"):
            rule_col = i
        elif col_name in ("剪輯原因", "reason", "reasons", "notes", "description", "label", "comment"):
            reason_col = i

    has_header = (start_col != -1 and end_col != -1) or (start_col != -1 and cam_col != -1)
    data_rows = raw_rows[1:] if has_header else raw_rows

    if not has_header:
        # Default column ordering fallback: [Start_Time, End_Time, Best_Camera, ...]
        start_col = 0
        end_col = 1
        cam_col = 2
        rule_col = 3 if len(raw_rows[0]) > 3 else -1
        reason_col = 4 if len(raw_rows[0]) > 4 else -1

    for idx, row in enumerate(data_rows, start=1):
        if not row:
            continue
        try:
            start_raw = row[start_col] if start_col != -1 and start_col < len(row) else "0"
            end_raw = row[end_col] if end_col != -1 and end_col < len(row) else None
            cam_raw = row[cam_col] if cam_col != -1 and cam_col < len(row) else ""
            rule_raw = row[rule_col] if rule_col != -1 and rule_col < len(row) else ""
            reason_raw = row[reason_col] if reason_col != -1 and reason_col < len(row) else ""

            start_s = parse_edl_time_to_seconds(start_raw)
            end_s = parse_edl_time_to_seconds(end_raw) if end_raw else None

            segments.append({
                "index": idx,
                "start_sec": start_s,
                "end_sec": end_s,
                "camera": cam_raw.strip(),
                "rule": rule_raw.strip(),
                "reason": reason_raw.strip()
            })
        except Exception as e:
            print(f"[Warning] Skipping unparseable CSV row #{idx}: {row} ({e})", file=sys.stderr)

    return segments


def auto_discover_camera_files(media_dir):
    """
    Auto-discover camera video files in media_dir.
    Prioritizes full synchronized camera masters (*_synced.mp4).
    Maps CAM1 -> 1st camera, CAM2 -> 2nd camera, etc.
    """
    if not media_dir or not os.path.exists(media_dir):
        return {}

    mapping = {}
    all_files = sorted(os.listdir(media_dir))
    candidates = []

    # 1. Prioritize full synchronized camera masters (*_synced.mp4)
    synced_files = [
        f for f in all_files
        if any(f.lower().endswith(ext) for ext in (".mp4", ".mov", ".mkv", ".m4v"))
        and "synced" in f.lower() and "merged" not in f.lower() and "final" not in f.lower() and "seg_" not in f.lower()
    ]
    if synced_files:
        candidates = synced_files

    # 2. Fallback: all non-intermediate video files
    if not candidates:
        for f in all_files:
            if any(f.lower().endswith(ext) for ext in (".mp4", ".mov", ".mkv", ".m4v")):
                if "merged" not in f.lower() and "final" not in f.lower() and "seg_" not in f.lower():
                    candidates.append(f)

    # Map CAM1, CAM2 ...
    for idx, fname in enumerate(candidates, start=1):
        mapping[f"CAM{idx}"] = fname
        mapping[f"cam{idx}"] = fname
        mapping[f"CAM_{idx}"] = fname
        mapping[f"C{idx}"] = fname

    return mapping


def resolve_media_file(camera_identifier, media_dir=None, camera_map=None):
    """
    Resolve camera string (e.g. CAM1, CAM2, or filename) to an actual video file path.
    """
    camera_map = camera_map or {}
    cam_str = camera_identifier.strip()
    cam_upper = cam_str.upper()
    cam_lower = cam_str.lower()

    # 1. Match from provided camera_map
    effective_name = cam_str
    if cam_str in camera_map:
        effective_name = camera_map[cam_str]
    elif cam_upper in camera_map:
        effective_name = camera_map[cam_upper]
    elif cam_lower in camera_map:
        effective_name = camera_map[cam_lower]

    eff_lower = effective_name.lower()

    # 2. Direct absolute or relative path check
    if os.path.exists(effective_name):
        return os.path.abspath(effective_name)

    # 3. Search within media_dir
    if media_dir and os.path.exists(media_dir):
        # Exact filename
        candidate = os.path.join(media_dir, effective_name)
        if os.path.exists(candidate):
            return os.path.abspath(candidate)

        # Check with video extensions
        for ext in (".mp4", ".mov", ".mkv", ".m4v", ".MP4", ".MOV"):
            candidate = os.path.join(media_dir, f"{effective_name}{ext}")
            if os.path.exists(candidate):
                return os.path.abspath(candidate)

        # Auto-discovery
        discovered = auto_discover_camera_files(media_dir)
        if cam_upper in discovered:
            target = os.path.join(media_dir, discovered[cam_upper])
            if os.path.exists(target):
                return os.path.abspath(target)

    raise FileNotFoundError(f"Could not resolve video file for camera '{camera_identifier}' (Mapped: '{effective_name}', Search Dir: {media_dir})")


def cut_segment_stream_copy(input_path, output_path, start_sec, end_sec):
    """
    Extract a segment using fast lossless stream copying.
    """
    ensure_ffmpeg_in_path()
    dur_sec = end_sec - start_sec if end_sec is not None else None
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]

    cmd.extend(["-ss", format_seconds(start_sec), "-i", input_path])
    if dur_sec is not None and dur_sec > 0:
        cmd.extend(["-t", format_seconds(dur_sec)])
    elif end_sec is not None:
        cmd.extend(["-to", format_seconds(end_sec)])

    cmd.extend(["-c:v", "copy", "-c:a", "copy", output_path])
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Stream-copy cut failed: {res.stderr}")
    return output_path


def probe_video_stream_spec(video_path):
    """
    Probe reference video resolution, frame rate, and audio parameters via ffprobe
    so rendered split-screen segments match single-camera segments for clean concat.
    """
    spec = {
        "width": 1920,
        "height": 1080,
        "fps": None,
        "audio_sr": 48000,
        "audio_channels": 2,
    }
    if not video_path or not os.path.isfile(video_path):
        return spec
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,width,height,avg_frame_rate,r_frame_rate,sample_rate,channels",
            "-of", "json",
            video_path,
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if res.returncode != 0 or not res.stdout.strip():
            return spec
        payload = json.loads(res.stdout)
        for st in payload.get("streams") or []:
            ctype = st.get("codec_type")
            if ctype == "video":
                if st.get("width") and st.get("height"):
                    spec["width"] = int(st["width"])
                    spec["height"] = int(st["height"])
                fps_raw = st.get("avg_frame_rate") or st.get("r_frame_rate")
                if fps_raw and fps_raw != "0/0":
                    spec["fps"] = str(fps_raw)
            elif ctype == "audio":
                if st.get("sample_rate"):
                    spec["audio_sr"] = int(st["sample_rate"])
                if st.get("channels"):
                    spec["audio_channels"] = int(st["channels"])
    except Exception:
        pass
    return spec


def cut_split_segment_reencode(left_path, right_path, output_path, start_sec, end_sec,
                               geometry, audio_input_idx=0,
                               fps=None, audio_sr=48000, audio_channels=2,
                               encoder="h264_videotoolbox", video_bitrate="8000k",
                               audio_bitrate="192k"):
    """
    Render a side-by-side split-screen segment from two synchronized camera masters
    matching single-camera output resolution, fps, and audio stream parameters.
    """
    dur_sec = max(0.001, end_sec - start_sec)
    fc = build_split_ffmpeg_filter_complex(geometry)
    audio_map = f"{int(audio_input_idx)}:a?"

    def _build_cmd(enc, use_hwaccel=True):
        c = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        if use_hwaccel and enc == "h264_videotoolbox":
            c.extend(["-hwaccel", "videotoolbox"])
        c.extend(["-ss", format_seconds(start_sec), "-t", format_seconds(dur_sec), "-i", left_path])
        if use_hwaccel and enc == "h264_videotoolbox":
            c.extend(["-hwaccel", "videotoolbox"])
        c.extend(["-ss", format_seconds(start_sec), "-t", format_seconds(dur_sec), "-i", right_path])
        c.extend([
            "-filter_complex", fc,
            "-map", "[vout]",
            "-map", audio_map,
            "-c:v", enc,
            "-b:v", video_bitrate,
            "-pix_fmt", "yuv420p",
        ])
        if fps:
            c.extend(["-r", str(fps)])
        c.extend([
            "-c:a", "aac",
            "-b:a", audio_bitrate,
            "-ar", str(int(audio_sr)),
            "-ac", str(int(audio_channels)),
            "-shortest",
            output_path,
        ])
        return c

    cmd = _build_cmd(encoder, use_hwaccel=True)
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 and encoder == "h264_videotoolbox":
        cmd = _build_cmd(encoder, use_hwaccel=False)
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        if encoder != "libx264":
            cmd = _build_cmd("libx264", use_hwaccel=False)
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Split-screen render failed: {res.stderr}")
    return output_path


def cut_segment_reencode(input_path, output_path, start_sec, end_sec,
                         encoder="h264_videotoolbox", video_bitrate="8000k", audio_bitrate="192k"):
    """
    Extract a segment using frame-accurate hardware-accelerated decoding and re-encoding with fast input seeking.
    """
    ensure_ffmpeg_in_path()
    dur_sec = max(0.001, end_sec - start_sec)

    def _build_cmd(enc, use_hwaccel=True):
        c = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        if use_hwaccel and enc == "h264_videotoolbox":
            c.extend(["-hwaccel", "videotoolbox"])
        c.extend([
            "-ss", format_seconds(start_sec),
            "-i", input_path,
            "-t", format_seconds(dur_sec),
            "-c:v", enc,
            "-b:v", video_bitrate,
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", audio_bitrate,
            output_path
        ])
        return c

    cmd = _build_cmd(encoder, use_hwaccel=True)
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 and encoder == "h264_videotoolbox":
        cmd = _build_cmd(encoder, use_hwaccel=False)
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        if encoder != "libx264":
            cmd = _build_cmd("libx264", use_hwaccel=False)
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Re-encode cut failed: {res.stderr}")
    return output_path


def concatenate_segments(segment_paths, output_path, concat_list_path=None):
    """
    Concatenate video segments using FFmpeg concat demuxer.
    """
    if not segment_paths:
        raise ValueError("No segments provided for concatenation.")

    ensure_ffmpeg_in_path()
    list_path = concat_list_path or os.path.join(os.path.dirname(output_path), "concat_manifest.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for p in segment_paths:
            abs_p = os.path.abspath(p)
            f.write(f"file '{abs_p}'\n")

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0",
        "-i", list_path,
        "-c", "copy",
        output_path
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg concat demuxer failed: {res.stderr}")

    if os.path.exists(list_path) and not concat_list_path:
        os.remove(list_path)
    return output_path


def render_edl_to_video(edl_path, output_path=None, media_dir=None, camera_map=None,
                        re_encode=True, encoder="h264_videotoolbox",
                        video_bitrate="8000k", audio_bitrate="192k",
                        workers=4, keep_temp=False, temp_dir=None,
                        strict_edl=False, lang="en",
                        split_style=DEFAULT_SPLIT_STYLE,
                        split_gap=DEFAULT_SPLIT_GAP_PX,
                        framing_json=None,
                        camera_crop_x=None):
    """
    Main pipeline to render an EDL CSV file into a final cut video.
    Default: Frame-accurate hardware-accelerated re-encoding with h264_videotoolbox.
    """
    ensure_ffmpeg_in_path()
    t0 = time.time()
    segments = load_edl_csv(edl_path)
    if not segments:
        raise ValueError(f"No valid segments found in EDL file: {edl_path}")

    edl_basename = os.path.basename(edl_path)
    edl_dir = os.path.dirname(os.path.abspath(edl_path))

    # Derive output_path if not provided (default: final_cut_full.mp4)
    if not output_path:
        output_path = os.path.join(edl_dir, "final_cut_full.mp4")

    # Media directory defaults to EDL directory if not provided
    media_dir = media_dir or edl_dir

    total_segments = len(segments)
    cam_mapping = parse_camera_map(camera_map)

    # Auto-discover cameras from media_dir if not specified
    if not cam_mapping and media_dir:
        cam_mapping = auto_discover_camera_files(media_dir)

    known_cams = list(cam_mapping.keys()) if cam_mapping else None
    val_result = validate_edl_file(edl_path, known_cameras=known_cams, lang=lang)
    print(f"\n{format_validation_report(val_result, lang=lang)}")
    if val_result.has_error and strict_edl:
        print(f"\n[Error] EDL validation failed with errors for {edl_basename} under --strict-edl mode.", file=sys.stderr)
        sys.exit(1)

    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    # Load camera_framing.json & optional manual crop-x overrides for SPLIT shots
    framing_data = {}
    if framing_json:
        framing_data = load_camera_framing(framing_json)
    else:
        framing_data = load_camera_framing(media_dir) or load_camera_framing(edl_dir)
    crop_x_overrides = parse_camera_crop_x_overrides(camera_crop_x)

    custom_temp = temp_dir is not None
    work_temp_dir = temp_dir or tempfile.mkdtemp(prefix="edl_render_")
    os.makedirs(work_temp_dir, exist_ok=True)

    print("\n" + "=" * 78)
    print(f"🎬  EDL to Video Renderer: Assembling {total_segments} Cuts from CSV")
    print("=" * 78)
    print(f"  • EDL CSV File : {edl_path}")
    print(f"  • Output Target: {output_path}")
    print(f"  • Media Dir    : {media_dir}")
    print(f"  • Cutting Mode : {'Frame-Accurate Re-encode (' + encoder + ')' if re_encode else 'Lossless Stream Copy (-c copy)'}")
    print(f"  • Split Mode   : style={split_style}, gap={split_gap}px")
    if framing_data.get("cameras"):
        print(f"  • Framing Meta : Loaded ({len(framing_data['cameras'])} cameras from {FRAMING_FILENAME})")
    print(f"  • Concurrency  : {workers} workers")
    print("-" * 78)

    # Probe reference video geometry from CAM1 (or first resolved camera) for seamless concat
    ref_spec = {"width": 1920, "height": 1080, "fps": None, "audio_sr": 48000, "audio_channels": 2}
    try:
        ref_cam_file = resolve_media_file("CAM1", media_dir=media_dir, camera_map=cam_mapping)
        ref_spec = probe_video_stream_spec(ref_cam_file)
    except FileNotFoundError:
        pass

    resolved_tasks = []
    total_duration = 0.0

    for seg in segments:
        idx = seg["index"]
        start_s = seg["start_sec"]
        end_s = seg["end_sec"]
        cam_id = seg["camera"]
        rule = seg.get("rule", "")
        reason = seg.get("reason", "")

        if end_s is not None:
            seg_dur = max(0.0, end_s - start_s)
            total_duration += seg_dur
        else:
            seg_dur = 0.0

        seg_out = os.path.join(work_temp_dir, f"seg_{idx:04d}.mp4")
        spec = parse_camera_spec(cam_id)

        if spec.layout == SPLIT_LAYOUT and spec.is_valid_syntax and len(spec.cameras) == 2:
            left_cam, right_cam = spec.cameras
            left_file = resolve_media_file(left_cam, media_dir=media_dir, camera_map=cam_mapping)
            right_file = resolve_media_file(right_cam, media_dir=media_dir, camera_map=cam_mapping)
            if ref_spec["fps"] is None:
                ref_spec = probe_video_stream_spec(left_file)

            cx_l = resolve_camera_center_x(left_cam, framing_data, crop_x_overrides)
            cx_r = resolve_camera_center_x(right_cam, framing_data, crop_x_overrides)
            geom = compute_split_geometry(
                cx_left=cx_l,
                cx_right=cx_r,
                canvas_width=ref_spec["width"],
                canvas_height=ref_spec["height"],
                style=split_style,
                gap_px=split_gap,
            )
            # Prefer CAM1 master audio if present in the split to stay consistent with Stage 3A
            audio_input_idx = 1 if right_cam.strip().upper() == "CAM1" else 0

            resolved_tasks.append({
                "index": idx,
                "is_split": True,
                "left_src": left_file,
                "right_src": right_file,
                "geometry": geom,
                "audio_input_idx": audio_input_idx,
                "output": seg_out,
                "start": start_s,
                "end": end_s,
                "camera": cam_id,
                "rule": rule,
                "reason": reason,
                "dur": seg_dur,
            })
        else:
            src_file = resolve_media_file(cam_id, media_dir=media_dir, camera_map=cam_mapping)
            if ref_spec["fps"] is None:
                ref_spec = probe_video_stream_spec(src_file)
            resolved_tasks.append({
                "index": idx,
                "is_split": False,
                "src": src_file,
                "output": seg_out,
                "start": start_s,
                "end": end_s,
                "camera": cam_id,
                "src_basename": os.path.basename(src_file),
                "rule": rule,
                "reason": reason,
                "dur": seg_dur,
            })

    print(f"  ℹ️  Estimated Total Output Duration: {format_seconds(total_duration)} ({total_duration:.2f}s)\n")

    from modules.progress import LiveTicker

    # Step 1: Extract all segments in parallel
    print(f"[Stage 3B - Step 1/2] ✂️  Extracting {total_segments} video segments...", flush=True)
    seg_outputs = [None] * total_segments

    def _process_single_segment(task):
        t_start = time.time()
        idx = task["index"]
        dst = task["output"]
        s = task["start"]
        e = task["end"]
        cam = task["camera"]
        rule_desc = f" ({task['rule']})" if task.get("rule") else ""

        if task.get("is_split"):
            cut_split_segment_reencode(
                task["left_src"],
                task["right_src"],
                dst,
                s,
                e,
                geometry=task["geometry"],
                audio_input_idx=task["audio_input_idx"],
                fps=ref_spec.get("fps"),
                audio_sr=ref_spec.get("audio_sr", 48000),
                audio_channels=ref_spec.get("audio_channels", 2),
                encoder=encoder,
                video_bitrate=video_bitrate,
                audio_bitrate=audio_bitrate,
            )
        elif re_encode:
            cut_segment_reencode(
                task["src"], dst, s, e, encoder=encoder,
                video_bitrate=video_bitrate, audio_bitrate=audio_bitrate
            )
        else:
            try:
                cut_segment_stream_copy(task["src"], dst, s, e)
            except Exception as stream_err:
                print(f"    [Fallback] Segment #{idx} stream-copy failed ({stream_err}), falling back to re-encode...", flush=True)
                cut_segment_reencode(
                    task["src"], dst, s, e, encoder=encoder,
                    video_bitrate=video_bitrate, audio_bitrate=audio_bitrate
                )

        elapsed = time.time() - t_start
        return idx, dst, cam, s, e, elapsed, rule_desc

    with LiveTicker(f"Stage 3B Step 1/2: Extracting {total_segments} rough-cut segments"):
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(_process_single_segment, task): task for task in resolved_tasks}
            completed_count = 0
            for future in as_completed(futures):
                idx, dst, cam, s, e, elapsed, rule_desc = future.result()
                seg_outputs[idx - 1] = dst
                completed_count += 1
                progress_pct = (completed_count / total_segments) * 100
                print(f"  [{completed_count:02d}/{total_segments:02d} ({progress_pct:4.0f}%)] Cut #{idx:02d} | {cam} ({format_seconds(s)} → {format_seconds(e)}) [{elapsed:.2f}s]{rule_desc}", flush=True)

    # Step 2: Concatenate all segments
    print(f"\n[Stage 3B - Step 2/2] 🔗 Concatenating all {total_segments} segments into final edited video...", flush=True)
    concat_list_file = os.path.join(work_temp_dir, "concat_manifest.txt")
    with LiveTicker(f"Stage 3B Step 2/2: Concatenating {total_segments} segments into {os.path.basename(output_path)}"):
        concatenate_segments(seg_outputs, output_path, concat_list_path=concat_list_file)

    total_time = time.time() - t0
    file_size_mb = os.path.getsize(output_path) / (1024 * 1024)

    # Cleanup temporary segment files
    if not keep_temp and not custom_temp:
        shutil.rmtree(work_temp_dir, ignore_errors=True)

    print("\n" + "=" * 78)
    print("✅  EDL Video Assembly Completed Successfully!")
    print(f"  • Output File  : {output_path} ({file_size_mb:.1f} MB)")
    print(f"  • Total Cuts   : {total_segments} segments")
    print(f"  • Total Time   : {total_time:.2f}s (Average {total_time / total_segments:.2f}s per cut)")
    print("=" * 78 + "\n")
    return output_path


def main():
    ensure_ffmpeg_in_path()
    parser = argparse.ArgumentParser(
        description="EDL CSV to Video Renderer: Convert an Edit Decision List (CSV format like 1.csv) into a final edited video.",
        formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--edl", required=True, help="Path to input EDL CSV file (e.g. edl_full.csv)")
    parser.add_argument("-o", "--output", default=None, help="Path to output video file (default: final_cut_full.mp4)")
    parser.add_argument("--media-dir", default=None, help="Directory containing source camera video files")
    parser.add_argument("--camera-map", default=None, help="Camera name to file mapping (e.g. CAM1=CAM1_synced.mp4,CAM2=CAM2_synced.mp4)")

    # Encoding options
    parser.add_argument("--stream-copy", action="store_true", help="Force raw stream-copy without re-encoding (may cause non-keyframe glitches)")
    parser.add_argument("--encoder", default="h264_videotoolbox", help="Video encoder for frame-accurate re-encoding (default: h264_videotoolbox, fallback: libx264)")
    parser.add_argument("--video-bitrate", default="8000k", help="Video bitrate for re-encoding (default: 8000k)")
    parser.add_argument("--audio-bitrate", default="192k", help="Audio bitrate for re-encoding (default: 192k)")

    # Performance
    parser.add_argument("--workers", type=int, default=4, help="Parallel worker threads for segment extraction (default: 4)")
    parser.add_argument("--keep-temp", action="store_true", help="Keep temporary segment files for inspection")
    parser.add_argument("--temp-dir", default=None, help="Custom temporary directory for segments")
    parser.add_argument("--strict-edl", action="store_true",
                        help="EDL 驗證出現 ERROR 時中斷執行（預設僅警告並繼續）")
    parser.add_argument("--lang", default="en",
                        help="Language for the EDL validation report (default: en)")
    parser.add_argument("--split-style", choices=list(VALID_SPLIT_STYLES), default=DEFAULT_SPLIT_STYLE,
                        help="Split-screen framing style: 'crop' (50/50 full-height subject-centered crop, default) or 'fit' (16:9 side-by-side dual box)")
    parser.add_argument("--split-gap", type=int, default=DEFAULT_SPLIT_GAP_PX,
                        help="Center divider width in pixels for split-screen shots (default: 4, set 0 for seamless)")
    parser.add_argument("--framing-json", default=None,
                        help="Optional path to camera_framing.json (auto-discovered in media/EDL directory by default)")
    parser.add_argument("--camera-crop-x", default=None,
                        help="Manual normalized horizontal subject center overrides, e.g. 'CAM1=0.35,CAM2=0.65'")

    args = parser.parse_args()

    try:
        render_edl_to_video(
            edl_path=args.edl,
            output_path=args.output,
            media_dir=args.media_dir,
            camera_map=args.camera_map,
            re_encode=not args.stream_copy,
            encoder=args.encoder,
            video_bitrate=args.video_bitrate,
            audio_bitrate=args.audio_bitrate,
            workers=args.workers,
            keep_temp=args.keep_temp,
            temp_dir=args.temp_dir,
            strict_edl=args.strict_edl,
            lang=args.lang,
            split_style=args.split_style,
            split_gap=args.split_gap,
            framing_json=args.framing_json,
            camera_crop_x=args.camera_crop_x,
        )
    except Exception as e:
        print(f"\n[Error] EDL rendering failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
