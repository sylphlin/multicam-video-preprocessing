"""
Universal Multi-Camera Composite Layout & Split-Screen Geometry Module (edl_layout.py).
Single Source of Truth (SSOT) for parsing EDL camera specifications (single and composite),
normalizing eyeline facing order, and computing pixel-aligned geometry for both
Stage 3A (FCP7 XML Basic Motion + Crop) and Stage 3B (FFmpeg filter_complex).

Supported Best_Camera syntax (comma-free to prevent CSV quoting breaks):
  - Single camera : CAM1, CAM2, ...
  - Split screen  : SPLIT:CAM1+CAM2 (ordered Left + Right)

Designed for extensibility to future composite layouts (e.g., PIP, GRID) without
changing the 5-column EDL CSV schema.
"""

from dataclasses import dataclass
import re
from typing import Dict, List, Optional, Sequence, Tuple


SINGLE_LAYOUT = "SINGLE"
SPLIT_LAYOUT = "SPLIT"

SUPPORTED_COMPOSITE_LAYOUTS: Dict[str, Dict[str, int]] = {
    SPLIT_LAYOUT: {"min_cams": 2, "max_cams": 2},
}

DEFAULT_SPLIT_STYLE = "crop"
VALID_SPLIT_STYLES = ("crop", "fit")
DEFAULT_SPLIT_GAP_PX = 4


@dataclass(frozen=True)
class CameraSpec:
    """Parsed representation of an EDL Best_Camera cell."""

    raw: str
    layout: str
    cameras: Tuple[str, ...]
    error: Optional[str] = None

    @property
    def is_composite(self) -> bool:
        return self.layout != SINGLE_LAYOUT

    @property
    def is_valid_syntax(self) -> bool:
        return self.error is None and len(self.cameras) > 0

    @property
    def has_duplicate_cameras(self) -> bool:
        normalized = [c.strip().upper() for c in self.cameras if c.strip()]
        return len(normalized) != len(set(normalized))

    def canonical_str(self) -> str:
        if not self.cameras:
            return self.raw
        if self.layout == SINGLE_LAYOUT:
            return self.cameras[0]
        return f"{self.layout}:{'+'.join(self.cameras)}"


def parse_camera_spec(raw_cam: str) -> CameraSpec:
    """
    Parse an EDL Best_Camera string into a structured CameraSpec.

    Examples:
      - "CAM1"            -> CameraSpec(layout="SINGLE", cameras=("CAM1",))
      - "SPLIT:CAM1+CAM2" -> CameraSpec(layout="SPLIT", cameras=("CAM1", "CAM2"))
      - "split:cam2+cam1" -> CameraSpec(layout="SPLIT", cameras=("cam2", "cam1"))
    """
    cleaned = str(raw_cam or "").strip()
    if not cleaned:
        return CameraSpec(raw="", layout=SINGLE_LAYOUT, cameras=(), error="empty")

    if ":" not in cleaned:
        return CameraSpec(raw=cleaned, layout=SINGLE_LAYOUT, cameras=(cleaned,), error=None)

    prefix, body = cleaned.split(":", 1)
    layout_upper = prefix.strip().upper()
    parts = [p.strip() for p in body.split("+")]

    if not parts or any(not p for p in parts):
        return CameraSpec(
            raw=cleaned,
            layout=layout_upper or SINGLE_LAYOUT,
            cameras=tuple(p for p in parts if p),
            error="empty_sub_camera",
        )

    if layout_upper not in SUPPORTED_COMPOSITE_LAYOUTS:
        return CameraSpec(
            raw=cleaned,
            layout=layout_upper,
            cameras=tuple(parts),
            error="unsupported_layout",
        )

    limits = SUPPORTED_COMPOSITE_LAYOUTS[layout_upper]
    if len(parts) < limits["min_cams"] or len(parts) > limits["max_cams"]:
        return CameraSpec(
            raw=cleaned,
            layout=layout_upper,
            cameras=tuple(parts),
            error="invalid_camera_count",
        )

    return CameraSpec(raw=cleaned, layout=layout_upper, cameras=tuple(parts), error=None)


def format_camera_spec(layout: str, cameras: Sequence[str]) -> str:
    """Format a layout name and ordered camera tokens back into canonical EDL notation."""
    clean_cams = [str(c).strip() for c in cameras if str(c).strip()]
    if not clean_cams:
        return ""
    layout_upper = str(layout or SINGLE_LAYOUT).strip().upper()
    if layout_upper == SINGLE_LAYOUT:
        return clean_cams[0]
    return f"{layout_upper}:{'+'.join(clean_cams)}"


def _lookup_framing_entry(framing_map: Optional[Dict[str, dict]], cam_name: str) -> Optional[dict]:
    """Case-insensitive lookup of a camera entry inside a framing_map dict."""
    if not framing_map or not cam_name:
        return None
    cameras_dict = framing_map.get("cameras") if isinstance(framing_map.get("cameras"), dict) else framing_map
    if not isinstance(cameras_dict, dict):
        return None

    clean = cam_name.strip()
    if clean in cameras_dict:
        return cameras_dict[clean]
    upper = clean.upper()
    for k, v in cameras_dict.items():
        if str(k).strip().upper() == upper:
            return v
    return None


def _normalize_facing(val: Optional[str]) -> str:
    if not val:
        return "unknown"
    v = str(val).strip().lower()
    if v in ("left", "l", "朝左", "向左", "左"):
        return "left"
    if v in ("right", "r", "朝右", "向右", "右"):
        return "right"
    if v in ("center", "front", "straight", "c", "正面", "正中", "中"):
        return "center"
    return "unknown"


def normalize_split_eyeline_order(
    cameras: Sequence[str],
    framing_map: Optional[Dict[str, dict]],
) -> Tuple[Tuple[str, ...], bool]:
    """
    Ensure two split-screen cameras face each other when they have opposite facing directions.

    Rules:
      - If Left camera faces 'left' and Right camera faces 'right' (back-to-back: <- | ->),
        swap them so Left faces 'right' and Right faces 'left' (facing each other: -> | <-).
      - If both cameras face the same direction (e.g., two panelists on the same side),
        or either is 'center'/'unknown', keep the original order untouched (never mirror).

    Returns:
      (ordered_cameras_tuple, was_swapped)
    """
    cams = tuple(str(c).strip() for c in cameras)
    if len(cams) != 2 or not framing_map:
        return cams, False

    left_entry = _lookup_framing_entry(framing_map, cams[0])
    right_entry = _lookup_framing_entry(framing_map, cams[1])
    if not left_entry or not right_entry:
        return cams, False

    left_dir = _normalize_facing(left_entry.get("facing_direction"))
    right_dir = _normalize_facing(right_entry.get("facing_direction"))

    if left_dir == "left" and right_dir == "right":
        return (cams[1], cams[0]), True
    return cams, False


def normalize_edl_rows_eyeline(
    rows: List[List[str]],
    framing_map: Optional[Dict[str, dict]],
) -> Tuple[List[List[str]], int]:
    """
    Scan EDL CSV rows and deterministically correct back-to-back SPLIT camera orders
    using camera_framing metadata. Does not modify single-camera rows or same-direction splits.

    Returns:
      (updated_rows, num_swapped)
    """
    if not rows or not framing_map:
        return rows, 0

    header = [str(h).strip().lower() for h in rows[0]]
    cam_col = -1
    for i, col_name in enumerate(header):
        if col_name in ("best_camera", "camera", "cam", "source", "source_file", "clip", "angle", "source_camera"):
            cam_col = i
            break

    has_header = cam_col != -1
    start_row = 1 if has_header else 0
    if not has_header:
        cam_col = 2

    updated: List[List[str]] = [list(rows[0])] if has_header else []
    swapped_count = 0

    for row in rows[start_row:]:
        new_row = list(row)
        if cam_col < len(new_row):
            spec = parse_camera_spec(new_row[cam_col])
            if spec.layout == SPLIT_LAYOUT and spec.is_valid_syntax and not spec.has_duplicate_cameras:
                ordered_cams, swapped = normalize_split_eyeline_order(spec.cameras, framing_map)
                if swapped:
                    new_row[cam_col] = format_camera_spec(SPLIT_LAYOUT, ordered_cams)
                    swapped_count += 1
        updated.append(new_row)

    return updated, swapped_count


def parse_camera_crop_x_overrides(override_str: Optional[str]) -> Dict[str, float]:
    """
    Parse CLI override string like 'CAM1=0.35,CAM2=0.65' into {'CAM1': 0.35, 'CAM2': 0.65}.
    Values are clamped to [0.0, 1.0].
    """
    if not override_str:
        return {}
    result: Dict[str, float] = {}
    for item in str(override_str).split(","):
        item = item.strip()
        if not item:
            continue
        sep = "=" if "=" in item else (":" if ":" in item else None)
        if not sep:
            continue
        k, v = item.split(sep, 1)
        key = k.strip().upper()
        try:
            val = max(0.0, min(1.0, float(v.strip())))
            if key:
                result[key] = val
        except ValueError:
            continue
    return result


def resolve_camera_center_x(
    cam_name: str,
    framing_map: Optional[Dict[str, dict]] = None,
    overrides: Optional[Dict[str, float]] = None,
    default: float = 0.5,
) -> float:
    """Resolve normalized horizontal subject center (0.0..1.0) with priority: CLI override > framing_map > default."""
    clean_upper = str(cam_name or "").strip().upper()
    if overrides and clean_upper in overrides:
        return max(0.0, min(1.0, float(overrides[clean_upper])))

    entry = _lookup_framing_entry(framing_map, cam_name)
    if entry and entry.get("subject_center_x") is not None:
        try:
            return max(0.0, min(1.0, float(entry["subject_center_x"])))
        except (TypeError, ValueError):
            pass

    return max(0.0, min(1.0, float(default)))


def compute_split_geometry(
    cx_left: float = 0.5,
    cx_right: float = 0.5,
    canvas_width: int = 1920,
    canvas_height: int = 1080,
    style: str = DEFAULT_SPLIT_STYLE,
    gap_px: int = DEFAULT_SPLIT_GAP_PX,
) -> Dict[str, object]:
    """
    Compute unified side-by-side split-screen geometry for both Stage 3A (FCP7 XML)
    and Stage 3B (FFmpeg filter_complex).

    Guarantees:
      - Even panel widths and heights for yuv420p codec compatibility.
      - Identical visual framing and center divider width in XML and rendered MP4.
      - Safe clamping of subject_center_x so crops never exceed source frame bounds.

    Returns dict with keys:
      style, canvas_width, canvas_height, panel_width, panel_height, gap_px,
      left:  {cx, crop_x, crop_w, crop_h, xml_scale, xml_center_horiz, xml_center_vert,
              xml_crop_left_pct, xml_crop_right_pct}
      right: {cx, crop_x, crop_w, crop_h, xml_scale, xml_center_horiz, xml_center_vert,
              xml_crop_left_pct, xml_crop_right_pct}
    """
    norm_style = str(style or DEFAULT_SPLIT_STYLE).strip().lower()
    if norm_style not in VALID_SPLIT_STYLES:
        raise ValueError(f"Unsupported split style '{style}'. Expected one of {VALID_SPLIT_STYLES}.")

    cw = max(4, int(canvas_width) & ~1)
    ch = max(4, int(canvas_height) & ~1)
    req_gap = max(0, int(gap_px))
    if req_gap >= cw // 2:
        req_gap = 0

    # Ensure each panel width is even so yuv420p FFmpeg crop/scale never fails
    panel_w = ((cw - req_gap) // 2) & ~1
    panel_w = max(2, panel_w)
    effective_gap = cw - 2 * panel_w

    w_frac = panel_w / float(cw)
    half_w_frac = w_frac / 2.0

    target_x_left = half_w_frac - 0.5
    target_x_right = 0.5 - half_w_frac

    if norm_style == "crop":
        clamped_l = max(half_w_frac, min(1.0 - half_w_frac, float(cx_left)))
        clamped_r = max(half_w_frac, min(1.0 - half_w_frac, float(cx_right)))

        crop_x_l = max(0, min(cw - panel_w, int(round((clamped_l - half_w_frac) * cw))))
        crop_x_r = max(0, min(cw - panel_w, int(round((clamped_r - half_w_frac) * cw))))

        # Derive XML percentages directly from exact integer pixel crop so XML & FFmpeg match pixel-for-pixel
        actual_cx_l = (crop_x_l + panel_w / 2.0) / float(cw)
        actual_cx_r = (crop_x_r + panel_w / 2.0) / float(cw)

        left_spec = {
            "cx": round(actual_cx_l, 6),
            "crop_x": crop_x_l,
            "crop_w": panel_w,
            "crop_h": ch,
            "xml_scale": 100.0,
            "xml_center_horiz": round(target_x_left - (actual_cx_l - 0.5), 6),
            "xml_center_vert": 0.0,
            "xml_crop_left_pct": round((crop_x_l / float(cw)) * 100.0, 4),
            "xml_crop_right_pct": round(((cw - crop_x_l - panel_w) / float(cw)) * 100.0, 4),
        }
        right_spec = {
            "cx": round(actual_cx_r, 6),
            "crop_x": crop_x_r,
            "crop_w": panel_w,
            "crop_h": ch,
            "xml_scale": 100.0,
            "xml_center_horiz": round(target_x_right - (actual_cx_r - 0.5), 6),
            "xml_center_vert": 0.0,
            "xml_crop_left_pct": round((crop_x_r / float(cw)) * 100.0, 4),
            "xml_crop_right_pct": round(((cw - crop_x_r - panel_w) / float(cw)) * 100.0, 4),
        }
        panel_h = ch
    else:  # "fit" (16:9 side-by-side dual box)
        panel_h = max(2, int(round(ch * w_frac)) & ~1)
        scale_pct = round(w_frac * 100.0, 4)

        left_spec = {
            "cx": 0.5,
            "crop_x": 0,
            "crop_w": panel_w,
            "crop_h": panel_h,
            "xml_scale": scale_pct,
            "xml_center_horiz": round(target_x_left, 6),
            "xml_center_vert": 0.0,
            "xml_crop_left_pct": 0.0,
            "xml_crop_right_pct": 0.0,
        }
        right_spec = {
            "cx": 0.5,
            "crop_x": 0,
            "crop_w": panel_w,
            "crop_h": panel_h,
            "xml_scale": scale_pct,
            "xml_center_horiz": round(target_x_right, 6),
            "xml_center_vert": 0.0,
            "xml_crop_left_pct": 0.0,
            "xml_crop_right_pct": 0.0,
        }

    return {
        "style": norm_style,
        "canvas_width": cw,
        "canvas_height": ch,
        "panel_width": panel_w,
        "panel_height": panel_h,
        "gap_px": effective_gap,
        "left": left_spec,
        "right": right_spec,
    }


def build_split_ffmpeg_filter_complex(geometry: Dict[str, object]) -> str:
    """
    Build the FFmpeg filter_complex string for combining input [0:v] (Left) and [1:v] (Right)
    into a single [vout] stream matching canvas_width x canvas_height.
    """
    style = geometry["style"]
    cw = int(geometry["canvas_width"])
    ch = int(geometry["canvas_height"])
    pw = int(geometry["panel_width"])
    ph = int(geometry["panel_height"])
    gap = int(geometry["gap_px"])
    left = geometry["left"]
    right = geometry["right"]

    if style == "crop":
        left_chain = (
            f"[0:v]scale={cw}:{ch}:force_original_aspect_ratio=increase,"
            f"crop={cw}:{ch},"
            f"crop={pw}:{ch}:{int(left['crop_x'])}:0,"
            f"setsar=1,format=yuv420p"
        )
        if gap > 0:
            left_chain += f",pad={pw + gap}:{ch}:0:0:black"
        left_chain += "[vl]"

        right_chain = (
            f"[1:v]scale={cw}:{ch}:force_original_aspect_ratio=increase,"
            f"crop={cw}:{ch},"
            f"crop={pw}:{ch}:{int(right['crop_x'])}:0,"
            f"setsar=1,format=yuv420p[vr]"
        )
    else:  # fit
        left_chain = (
            f"[0:v]scale={pw}:{ph}:force_original_aspect_ratio=decrease,"
            f"pad={pw}:{ch}:(ow-iw)/2:(oh-ih)/2:black,"
            f"setsar=1,format=yuv420p"
        )
        if gap > 0:
            left_chain += f",pad={pw + gap}:{ch}:0:0:black"
        left_chain += "[vl]"

        right_chain = (
            f"[1:v]scale={pw}:{ph}:force_original_aspect_ratio=decrease,"
            f"pad={pw}:{ch}:(ow-iw)/2:(oh-ih)/2:black,"
            f"setsar=1,format=yuv420p[vr]"
        )

    return f"{left_chain};{right_chain};[vl][vr]hstack=inputs=2[vout]"


def is_canonical_camera_name(cam_name: str) -> bool:
    """Return True if cam_name matches default canonical naming (^CAM\\d+$)."""
    return bool(re.match(r"^CAM\d+$", str(cam_name or "").strip(), re.IGNORECASE))
