"""
Unit & Integration Tests for Universal Split-Screen Architecture (tests/test_split_screen.py).
Covers:
  - edl_layout: SPLIT:LEFT+RIGHT parsing, eyeline normalization, unified XML/FFmpeg geometry
  - camera_framing: JSON response parsing, median aggregation, prompt context formatting
  - edl_validator: composite SPLIT validation (valid, unknown sub-cam, duplicate, bad count, empty)
  - export_fcp7_xml: backward-compatible 1-track XML vs 2-track V1+V2 split XML with Basic Motion + Crop
  - edl_to_video: end-to-end FFmpeg split-screen rendering & concatenation (when ffmpeg is installed)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "skills" / "multicam-video-preprocessing" / "scripts"))

from modules.edl_layout import (
    SPLIT_LAYOUT,
    build_split_ffmpeg_filter_complex,
    compute_split_geometry,
    format_camera_spec,
    normalize_edl_rows_eyeline,
    normalize_split_eyeline_order,
    parse_camera_crop_x_overrides,
    parse_camera_spec,
    resolve_camera_center_x,
)
from modules.camera_framing import (
    FRAMING_FILENAME,
    compute_sample_timestamps,
    format_framing_prompt_context,
    load_camera_framing,
    parse_framing_model_response,
    save_camera_framing,
)
from modules.edl_validator import validate_edl_rows
import export_fcp7_xml
import edl_to_video


class TestEdlLayout(unittest.TestCase):

    def test_parse_single_and_split_specs(self):
        s1 = parse_camera_spec("CAM1")
        self.assertFalse(s1.is_composite)
        self.assertTrue(s1.is_valid_syntax)
        self.assertEqual(s1.cameras, ("CAM1",))

        sp = parse_camera_spec("SPLIT:CAM2+CAM1")
        self.assertTrue(sp.is_composite)
        self.assertTrue(sp.is_valid_syntax)
        self.assertFalse(sp.has_duplicate_cameras)
        self.assertEqual(sp.layout, SPLIT_LAYOUT)
        self.assertEqual(sp.cameras, ("CAM2", "CAM1"))
        self.assertEqual(sp.canonical_str(), "SPLIT:CAM2+CAM1")

        sp_lower = parse_camera_spec("split: cam1 + cam2")
        self.assertTrue(sp_lower.is_valid_syntax)
        self.assertEqual(sp_lower.layout, SPLIT_LAYOUT)
        self.assertEqual(sp_lower.cameras, ("cam1", "cam2"))

    def test_parse_invalid_composite_specs(self):
        self.assertEqual(parse_camera_spec("").error, "empty")
        self.assertEqual(parse_camera_spec("SPLIT:CAM1+").error, "empty_sub_camera")
        self.assertEqual(parse_camera_spec("PIP:CAM1+CAM2").error, "unsupported_layout")
        self.assertEqual(parse_camera_spec("SPLIT:CAM1").error, "invalid_camera_count")
        self.assertEqual(parse_camera_spec("SPLIT:CAM1+CAM2+CAM3").error, "invalid_camera_count")

        dup = parse_camera_spec("SPLIT:CAM1+cam1")
        self.assertTrue(dup.is_valid_syntax)
        self.assertTrue(dup.has_duplicate_cameras)

    def test_eyeline_normalization_swaps_only_back_to_back(self):
        framing = {
            "cameras": {
                "CAM1": {"facing_direction": "right", "subject_center_x": 0.35},
                "CAM2": {"facing_direction": "left", "subject_center_x": 0.65},
                "CAM3": {"facing_direction": "left", "subject_center_x": 0.60},
                "CAM4": {"facing_direction": "center", "subject_center_x": 0.50},
            }
        }
        # Already facing each other (-> | <-): unchanged
        cams, swapped = normalize_split_eyeline_order(("CAM1", "CAM2"), framing)
        self.assertEqual(cams, ("CAM1", "CAM2"))
        self.assertFalse(swapped)

        # Back-to-back (<- | ->): auto-swapped to face each other
        cams, swapped = normalize_split_eyeline_order(("CAM2", "CAM1"), framing)
        self.assertEqual(cams, ("CAM1", "CAM2"))
        self.assertTrue(swapped)

        # Same direction (<- | <-, e.g. 2 guests on same side in 3-4 person panel): NOT swapped
        cams, swapped = normalize_split_eyeline_order(("CAM2", "CAM3"), framing)
        self.assertEqual(cams, ("CAM2", "CAM3"))
        self.assertFalse(swapped)

        # Center facing: NOT swapped
        cams, swapped = normalize_split_eyeline_order(("CAM2", "CAM4"), framing)
        self.assertEqual(cams, ("CAM2", "CAM4"))
        self.assertFalse(swapped)

    def test_normalize_edl_rows_eyeline(self):
        framing = {
            "cameras": {
                "CAM1": {"facing_direction": "right"},
                "CAM2": {"facing_direction": "left"},
            }
        }
        rows = [
            ["Start_Time", "End_Time", "Best_Camera", "剪輯規則", "剪輯原因"],
            ["00:00.000", "00:10.000", "CAM1", "Rule", "Reason"],
            ["00:10.000", "00:15.000", "SPLIT:CAM2+CAM1", "Rule", "Back to back"],
            ["00:15.000", "00:25.000", "SPLIT:CAM1+CAM2", "Rule", "Already facing"],
        ]
        updated, swap_count = normalize_edl_rows_eyeline(rows, framing)
        self.assertEqual(swap_count, 1)
        self.assertEqual(updated[2][2], "SPLIT:CAM1+CAM2")
        self.assertEqual(updated[3][2], "SPLIT:CAM1+CAM2")
        self.assertEqual(updated[1][2], "CAM1")

    def test_compute_split_geometry_crop_pixel_alignment(self):
        # 1920x1080 with 4px gap -> 958 + 4 + 958 = 1920
        geom = compute_split_geometry(
            cx_left=0.35, cx_right=0.65,
            canvas_width=1920, canvas_height=1080,
            style="crop", gap_px=4,
        )
        self.assertEqual(geom["panel_width"], 958)
        self.assertEqual(geom["gap_px"], 4)
        self.assertEqual(geom["panel_width"] * 2 + geom["gap_px"], 1920)

        # Verify Left visible window after XML shift lands exactly on [0, 958/1920]
        l = geom["left"]
        vis_l_start = (l["xml_crop_left_pct"] / 100.0) + l["xml_center_horiz"]
        vis_l_end = (1.0 - l["xml_crop_right_pct"] / 100.0) + l["xml_center_horiz"]
        self.assertAlmostEqual(vis_l_start, 0.0, places=4)
        self.assertAlmostEqual(vis_l_end, 958.0 / 1920.0, places=4)

        # Verify Right visible window after XML shift lands exactly on [962/1920, 1.0]
        r = geom["right"]
        vis_r_start = (r["xml_crop_left_pct"] / 100.0) + r["xml_center_horiz"]
        vis_r_end = (1.0 - r["xml_crop_right_pct"] / 100.0) + r["xml_center_horiz"]
        self.assertAlmostEqual(vis_r_start, 962.0 / 1920.0, places=4)
        self.assertAlmostEqual(vis_r_end, 1.0, places=4)

        # Verify clamping on extreme subject positions
        geom_extreme = compute_split_geometry(cx_left=0.02, cx_right=0.99, canvas_width=1920, canvas_height=1080, gap_px=0)
        self.assertEqual(geom_extreme["left"]["crop_x"], 0)
        self.assertEqual(geom_extreme["right"]["crop_x"], 960)

    def test_compute_split_geometry_fit_and_filter_complex(self):
        geom_fit = compute_split_geometry(
            cx_left=0.30, cx_right=0.70,
            canvas_width=1920, canvas_height=1080,
            style="fit", gap_px=4,
        )
        self.assertEqual(geom_fit["left"]["xml_crop_left_pct"], 0.0)
        self.assertEqual(geom_fit["left"]["xml_crop_right_pct"], 0.0)
        self.assertAlmostEqual(geom_fit["left"]["xml_scale"], (958.0 / 1920.0) * 100.0, places=3)
        self.assertEqual(geom_fit["panel_height"] % 2, 0)

        fc_fit = build_split_ffmpeg_filter_complex(geom_fit)
        self.assertIn("hstack=inputs=2[vout]", fc_fit)
        self.assertIn("pad=962:1080:0:0:black", fc_fit)

        geom_crop = compute_split_geometry(cx_left=0.35, cx_right=0.65, style="crop", gap_px=0)
        fc_crop = build_split_ffmpeg_filter_complex(geom_crop)
        self.assertIn("crop=960:1080:", fc_crop)
        self.assertNotIn("pad=962", fc_crop)

    def test_crop_x_override_priority(self):
        overrides = parse_camera_crop_x_overrides("CAM1=0.30, cam2=0.72")
        framing = {"cameras": {"CAM1": {"subject_center_x": 0.45}, "CAM2": {"subject_center_x": 0.60}}}
        self.assertAlmostEqual(resolve_camera_center_x("CAM1", framing, overrides), 0.30)
        self.assertAlmostEqual(resolve_camera_center_x("CAM2", framing, {}), 0.60)
        self.assertAlmostEqual(resolve_camera_center_x("CAM3", framing, {}), 0.50)
        self.assertEqual(format_camera_spec("SPLIT", ["CAM1", "CAM2"]), "SPLIT:CAM1+CAM2")


class TestCameraFraming(unittest.TestCase):

    def test_parse_framing_model_response_median_and_sanitization(self):
        raw = """```json
        {
          "cameras": {
            "CAM1": {
              "subject_center_x": 0.40,
              "sample_center_x": [0.34, 0.36, 0.60],
              "facing_direction": "right",
              "shot_type": "single",
              "confidence": 0.94
            },
            "CAM2": {
              "subject_center_x": 640,
              "facing_direction": "LEFT",
              "shot_type": "single",
              "confidence": 0.91
            },
            "CAM3": {
              "subject_center_x": 0.5,
              "facing_direction": "center",
              "shot_type": "two_shot",
              "confidence": 0.88
            }
          }
        }
        ```"""
        parsed = parse_framing_model_response(raw, ["CAM1", "CAM2", "CAM3"])
        self.assertAlmostEqual(parsed["CAM1"]["subject_center_x"], 0.36)
        self.assertEqual(parsed["CAM1"]["facing_direction"], "right")
        self.assertAlmostEqual(parsed["CAM2"]["subject_center_x"], 0.64)
        self.assertEqual(parsed["CAM2"]["facing_direction"], "left")
        self.assertEqual(parsed["CAM3"]["shot_type"], "two_shot")

    def test_save_load_and_prompt_context(self):
        payload = {
            "version": 1,
            "cameras": {
                "CAM1": {"subject_center_x": 0.36, "facing_direction": "right", "shot_type": "single"},
                "CAM2": {"subject_center_x": 0.64, "facing_direction": "left", "shot_type": "single"},
            },
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, FRAMING_FILENAME)
            save_camera_framing(payload, fpath)
            loaded = load_camera_framing(tmpdir)
            self.assertEqual(loaded["cameras"]["CAM1"]["facing_direction"], "right")
            ctx = format_framing_prompt_context(loaded)
            self.assertIn("CAM1", ctx)
            self.assertIn("朝右", ctx)
            self.assertIn("CAM2", ctx)
            self.assertIn("朝左", ctx)

    def test_compute_sample_timestamps(self):
        ts = compute_sample_timestamps(100.0, num_samples=3)
        self.assertEqual(ts, [25.0, 50.0, 75.0])
        self.assertEqual(compute_sample_timestamps(5.0, num_samples=3), [2.5])


class TestValidatorComposite(unittest.TestCase):

    def test_valid_split_edl_zero_issues(self):
        rows = [
            ["Start_Time", "End_Time", "Best_Camera", "剪輯規則", "剪輯原因"],
            ["00:00.000", "00:10.000", "CAM1", "[強制] 主講", "開場"],
            ["00:10.000", "00:18.000", "SPLIT:CAM1+CAM2", "[一般] 雙人分割", "同時討論"],
            ["00:18.000", "00:30.000", "CAM2", "[強制] 主講", "接續說明"],
        ]
        res_regex = validate_edl_rows(rows)
        self.assertFalse(res_regex.has_error)
        self.assertFalse(res_regex.has_warning)
        self.assertEqual(res_regex.cameras_used["SPLIT:CAM1+CAM2"], 1)

        res_list = validate_edl_rows(rows, known_cameras=["CAM1", "CAM2"])
        self.assertFalse(res_list.has_error)
        self.assertFalse(res_list.has_warning)

    def test_invalid_split_cases(self):
        # Unknown sub-camera
        r1 = validate_edl_rows(
            [["Start", "End", "Camera"], ["00:00.000", "00:10.000", "SPLIT:CAM1+CAM9"]],
            known_cameras=["CAM1", "CAM2"],
            lang="zh-TW",
        )
        self.assertFalse(r1.has_error)
        self.assertTrue(r1.has_warning)
        self.assertEqual(r1.issues[0].code, "W_UNKNOWN_CAMERA")
        self.assertIn("CAM9", r1.issues[0].message)

        # Duplicate sub-camera
        r2 = validate_edl_rows(
            [["Start", "End", "Camera"], ["00:00.000", "00:10.000", "SPLIT:CAM1+CAM1"]],
            known_cameras=["CAM1", "CAM2"],
            lang="en",
        )
        self.assertTrue(r2.has_warning)
        self.assertEqual(r2.issues[0].code, "W_UNKNOWN_CAMERA")

        # Empty sub-camera -> ERROR
        r3 = validate_edl_rows([["Start", "End", "Camera"], ["00:00.000", "00:10.000", "SPLIT:CAM1+"]])
        self.assertTrue(r3.has_error)
        self.assertEqual(r3.issues[0].code, "E_EMPTY_CAMERA")

        # Bad count & unsupported prefix -> WARN
        r4 = validate_edl_rows([["Start", "End", "Camera"], ["00:00.000", "00:10.000", "SPLIT:CAM1"]])
        self.assertEqual(r4.issues[0].code, "W_UNKNOWN_CAMERA")
        r5 = validate_edl_rows([["Start", "End", "Camera"], ["00:00.000", "00:10.000", "PIP:CAM1+CAM2"]])
        self.assertEqual(r5.issues[0].code, "W_UNKNOWN_CAMERA")


class TestFcp7XmlSplitExport(unittest.TestCase):

    def test_single_cam_xml_remains_single_track(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for name in ("CAM1_synced.mp4", "CAM2_synced.mp4"):
                Path(os.path.join(tmpdir, name)).write_bytes(b"0")
            edl_path = os.path.join(tmpdir, "edl_full.csv")
            with open(edl_path, "w", encoding="utf-8") as f:
                f.write("Start_Time,End_Time,Best_Camera,剪輯規則,剪輯原因\n")
                f.write("00:00.000,00:10.000,CAM1,[強制] 主講,測試\n")
                f.write("00:10.000,00:20.000,CAM2,[強制] 主講,測試\n")

            xml_out = os.path.join(tmpdir, "single.xml")
            export_fcp7_xml.export_fcp7_xml_pipeline(
                edl_files=[edl_path], output_path=xml_out, media_dir=tmpdir, strict_edl=True
            )
            root = ET.parse(xml_out).getroot()
            video_tracks = root.findall("./sequence/media/video/track")
            self.assertEqual(len(video_tracks), 1)
            self.assertEqual(len(video_tracks[0].findall("clipitem")), 2)

    def test_split_xml_emits_dual_track_with_subject_crop_filters(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for name in ("CAM1_synced.mp4", "CAM2_synced.mp4"):
                Path(os.path.join(tmpdir, name)).write_bytes(b"0")
            save_camera_framing(
                {
                    "version": 1,
                    "cameras": {
                        "CAM1": {"subject_center_x": 0.35, "facing_direction": "right", "shot_type": "single"},
                        "CAM2": {"subject_center_x": 0.65, "facing_direction": "left", "shot_type": "single"},
                    },
                },
                os.path.join(tmpdir, FRAMING_FILENAME),
            )
            edl_path = os.path.join(tmpdir, "edl_full.csv")
            with open(edl_path, "w", encoding="utf-8") as f:
                f.write("Start_Time,End_Time,Best_Camera,剪輯規則,剪輯原因\n")
                f.write("00:00.000,00:10.000,CAM1,[強制] 主講,開場\n")
                f.write("00:10.000,00:15.000,SPLIT:CAM1+CAM2,[一般] 雙人分割,同時發話 & 互動\n")
                f.write("00:15.000,00:25.000,CAM2,[強制] 主講,接續\n")

            xml_out = os.path.join(tmpdir, "split_crop.xml")
            export_fcp7_xml.export_fcp7_xml_pipeline(
                edl_files=[edl_path], output_path=xml_out, media_dir=tmpdir,
                strict_edl=True, split_style="crop", split_gap=4,
            )
            root = ET.parse(xml_out).getroot()
            video_tracks = root.findall("./sequence/media/video/track")
            self.assertEqual(len(video_tracks), 2)

            v1_clips = video_tracks[0].findall("clipitem")
            v2_clips = video_tracks[1].findall("clipitem")
            self.assertEqual(len(v1_clips), 3)
            self.assertEqual(len(v2_clips), 1)

            split_left = v1_clips[1]
            split_right = v2_clips[0]
            self.assertEqual(split_left.find("name").text, "CAM1 [SPLIT-L]")
            self.assertEqual(split_right.find("name").text, "CAM2 [SPLIT-R]")
            self.assertEqual(split_left.find("start").text, "300")
            self.assertEqual(split_left.find("end").text, "450")
            self.assertEqual(split_right.find("start").text, "300")
            self.assertEqual(split_right.find("end").text, "450")

            # Verify Basic Motion + Crop filters exist on both split clips
            l_effects = [e.text for e in split_left.findall("./filter/effect/effectid")]
            r_effects = [e.text for e in split_right.findall("./filter/effect/effectid")]
            self.assertEqual(l_effects, ["basic", "crop"])
            self.assertEqual(r_effects, ["basic", "crop"])

            # Verify fit mode omits Crop filter and scales to ~49.9%
            xml_fit = os.path.join(tmpdir, "split_fit.xml")
            export_fcp7_xml.export_fcp7_xml_pipeline(
                edl_files=[edl_path], output_path=xml_fit, media_dir=tmpdir,
                strict_edl=True, split_style="fit", split_gap=4,
            )
            fit_root = ET.parse(xml_fit).getroot()
            fit_v2 = fit_root.findall("./sequence/media/video/track")[1].findall("clipitem")[0]
            fit_effects = [e.text for e in fit_v2.findall("./filter/effect/effectid")]
            self.assertEqual(fit_effects, ["basic"])


class TestEdlToVideoSplitIntegration(unittest.TestCase):

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
    def test_render_edl_with_split_screen_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cam1 = os.path.join(tmpdir, "CAM1_synced.mp4")
            cam2 = os.path.join(tmpdir, "CAM2_synced.mp4")

            for dst, color, freq in ((cam1, "blue", 440), (cam2, "red", 660)):
                cmd = [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=25:d=3",
                    "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-ac", "2", "-ar", "48000",
                    dst,
                ]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertEqual(res.returncode, 0, msg=res.stderr)

            save_camera_framing(
                {
                    "version": 1,
                    "cameras": {
                        "CAM1": {"subject_center_x": 0.35, "facing_direction": "right", "shot_type": "single"},
                        "CAM2": {"subject_center_x": 0.65, "facing_direction": "left", "shot_type": "single"},
                    },
                },
                os.path.join(tmpdir, FRAMING_FILENAME),
            )

            edl_path = os.path.join(tmpdir, "edl_full.csv")
            with open(edl_path, "w", encoding="utf-8") as f:
                f.write("Start_Time,End_Time,Best_Camera,剪輯規則,剪輯原因\n")
                f.write("00:00.000,00:01.000,CAM1,[強制] 主講,A\n")
                f.write("00:01.000,00:02.000,SPLIT:CAM1+CAM2,[一般] 雙人分割,B\n")
                f.write("00:02.000,00:03.000,CAM2,[強制] 主講,C\n")

            out_mp4 = os.path.join(tmpdir, "final_cut_full.mp4")
            edl_to_video.render_edl_to_video(
                edl_path=edl_path,
                output_path=out_mp4,
                media_dir=tmpdir,
                encoder="libx264",
                workers=2,
                strict_edl=True,
                split_style="crop",
                split_gap=4,
            )

            self.assertTrue(os.path.isfile(out_mp4))
            self.assertGreater(os.path.getsize(out_mp4), 1000)

            spec = edl_to_video.probe_video_stream_spec(out_mp4)
            self.assertEqual(spec["width"], 320)
            self.assertEqual(spec["height"], 180)


if __name__ == "__main__":
    unittest.main()
