"""Process raw Playwright screen recordings (S4, S5, S6) into timed 1920x1080 30fps clips with pan-and-zoom."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
AUDIO_META = BUILD_DIR / "audio" / "narration_meta.json"
RAW_DIR = BUILD_DIR / "raw_recordings"
CLIPS_DIR = BUILD_DIR / "clips"
TMP_DIR = BUILD_DIR / "live_tmp"


def ffprobe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


def make_speed_badge_png(mult: int) -> Path:
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TMP_DIR / f"speed_badge_{mult}x.png"
    html = f"""<!DOCTYPE html><html><body style="margin:0;padding:8px;background:transparent;">
<div style="display:inline-flex;align-items:center;gap:8px;padding:10px 18px;border-radius:10px;
background:#2B1912;border:2px solid #261711;box-shadow:4px 4px 0 #F5A511;
color:#F5B316;font-family:'Segoe UI',sans-serif;font-size:24px;font-weight:700;letter-spacing:0.03em;">
&#9654;&#9654; {mult}&times;
</div></body></html>"""
    html_p = TMP_DIR / f"badge_{mult}x.html"
    html_p.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        pg = b.new_page(viewport={"width": 320, "height": 120}, device_scale_factor=1)
        pg.goto(html_p.as_uri())
        pg.locator("div").screenshot(path=str(out), omit_background=True)
        b.close()
    return out


def make_caption_chip_pngs(specs: list[tuple[str, str]]) -> dict[tuple[str, str], Path]:
    """Render crisp top-left caption chip PNGs once per unique (kicker, text) pair."""
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    unique = list(dict.fromkeys(specs))
    out_map: dict[tuple[str, str], Path] = {}
    if not unique:
        return out_map

    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        pg = b.new_page(viewport={"width": 1100, "height": 220}, device_scale_factor=1)
        for kicker, text in unique:
            key = hashlib.md5(f"{kicker}|{text}".encode("utf-8")).hexdigest()[:10]
            out = TMP_DIR / f"chip_{key}.png"
            html_p = TMP_DIR / f"chip_{key}.html"
            safe_k = kicker.replace("&", "&amp;").replace("<", "&lt;")
            safe_t = text.replace("&", "&amp;").replace("<", "&lt;")
            html = f"""<!DOCTYPE html><html><body style="margin:0;padding:8px;background:transparent;">
<div id="chip" style="display:inline-flex;align-items:center;gap:12px;max-width:860px;padding:10px 18px;
border-radius:10px;background:linear-gradient(180deg,#3A2318 0%,#2B1912 100%);
border:2px solid #261711;box-shadow:4px 4px 0 #F5A511;color:#FCEFE3;
font-family:'Geist','Segoe UI',system-ui,sans-serif;font-size:20px;font-weight:600;line-height:1.3;">
  <span style="display:inline-block;padding:3px 9px;border-radius:6px;background:#F5B316;color:#261711;
  font-size:14px;font-weight:800;letter-spacing:0.06em;text-transform:uppercase;white-space:nowrap;">{safe_k}</span>
  <span>{safe_t}</span>
</div></body></html>"""
            html_p.write_text(html, encoding="utf-8")
            pg.goto(html_p.as_uri())
            pg.locator("#chip").screenshot(path=str(out), omit_background=True)
            out_map[(kicker, text)] = out
        b.close()
    return out_map


def _piecewise_cos_expr(keyframes: list[tuple[float, float, float]], t_var: str = "((on-1)/30)") -> str:
    """
    Build a smooth piecewise cosine-eased ffmpeg expression from keyframes:
      keyframes = [(t_hold_start, t_hold_end, val), ...]
    Between keyframes[i-1].t_hold_end and keyframes[i].t_hold_start, cosine-eases val[i-1] -> val[i].
    """
    if len(keyframes) == 1:
        return f"{keyframes[0][2]:.5f}"

    branches: list[tuple[float, str]] = []
    for i, (ts, te, val) in enumerate(keyframes):
        if i > 0:
            prev_te = keyframes[i - 1][1]
            prev_v = keyframes[i - 1][2]
            dt = max(0.05, ts - prev_te)
            if abs(val - prev_v) < 1e-6:
                trans_expr = f"{val:.5f}"
            else:
                dv = val - prev_v
                trans_expr = f"({prev_v:.5f}+({dv:.5f})*(0.5-0.5*cos(PI*({t_var}-{prev_te:.4f})/{dt:.4f})))"
            branches.append((ts, trans_expr))
        branches.append((te, f"{val:.5f}"))

    expr = f"{keyframes[-1][2]:.5f}"
    for t_end, val_expr in reversed(branches[:-1]):
        expr = f"if(lt({t_var},{t_end:.4f}),{val_expr},{expr})"
    return expr


def _zoompan_filter(poses: list[tuple[float, float, float, float, float]]) -> str:
    """
    poses: list of (t_hold_start, t_hold_end, cx, cy, z) in segment output seconds.
    Upscales to 3840x2160 first so zoom up to 2.2x stays sharp without pixelation or pan jitter.
    """
    z_kf = [(a, b, z) for (a, b, _cx, _cy, z) in poses]
    cx_kf = [(a, b, cx) for (a, b, cx, _cy, _z) in poses]
    cy_kf = [(a, b, cy) for (a, b, _cx, cy, _z) in poses]

    z_expr = _piecewise_cos_expr(z_kf)
    cx_expr = _piecewise_cos_expr(cx_kf)
    cy_expr = _piecewise_cos_expr(cy_kf)

    x_expr = f"max(0,min(iw-iw/zoom,({cx_expr})*iw-(iw/zoom/2)))"
    y_expr = f"max(0,min(ih-ih/zoom,({cy_expr})*ih-(ih/zoom/2)))"
    return (
        "scale=3840:2160:flags=lanczos,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d=1:s=1920x1080:fps=30"
    )


def _apply_overlays_and_encode(
    src_video: Path,
    base_vf: str,
    out_mp4: Path,
    chips: list[tuple[float, float, Path]],
    badge_png: Path | None,
) -> None:
    """Run ffmpeg with base_vf, then overlay top-left caption chips and optional top-right speed badge."""
    inputs = ["-i", str(src_video)]
    filter_parts = [f"[0:v]{base_vf}[v0]"]
    cur = "[v0]"
    inp_idx = 1

    for idx, (t0, t1, chip_path) in enumerate(chips):
        inputs.extend(["-i", str(chip_path)])
        nxt = f"[vc{idx}]"
        filter_parts.append(
            f"{cur}[{inp_idx}:v]overlay=x=28:y=22:enable='between(t,{t0:.3f},{t1:.3f})'{nxt}"
        )
        cur = nxt
        inp_idx += 1

    if badge_png is not None:
        inputs.extend(["-i", str(badge_png)])
        nxt = "[vbadge]"
        filter_parts.append(f"{cur}[{inp_idx}:v]overlay=x=W-w-28:y=22{nxt}")
        cur = nxt

    filter_parts.append(f"{cur}format=yuv420p[vout]")
    fc = ";".join(filter_parts)

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            fc,
            "-map",
            "[vout]",
            "-c:v",
            "libx264",
            "-crf",
            "16",
            "-r",
            "30",
            str(out_mp4),
        ],
        check=True,
    )


def render_s5(target_dur: float) -> None:
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    m = json.loads((RAW_DIR / "s5_timings.json").read_text(encoding="utf-8"))
    s5a_path = Path(m["s5a_video"])
    s5b_path = Path(m["s5b_video"])
    a_start = max(0.0, float(m["s5a_ready_t"]) - 0.2)
    b_start = max(0.0, float(m["s5b_ready_t"]) - 0.2)

    xf = 0.35
    a_dur = 8.45 + xf / 2.0
    b_dur = target_dur - a_dur + xf
    a_actual_avail = ffprobe_duration(s5a_path) - a_start
    b_actual_avail = ffprobe_duration(s5b_path) - b_start

    a_pts = max(0.75, a_actual_avail / a_dur) if a_actual_avail < a_dur else 1.0
    b_pts = max(0.75, b_actual_avail / b_dur) if b_actual_avail < b_dur else 1.0

    chips_map = make_caption_chip_pngs(
        [
            ("BOXLITE", "Live shop page · Machine-readable prices & MCP"),
            ("BOXLITE", "Rate card & booking form · Never auto-confirms"),
            ("WELLKNOWN", "Listed & claim-verified in the AI agent directory"),
        ]
    )

    seg_a = TMP_DIR / "s5a_norm.mp4"
    seg_b = TMP_DIR / "s5b_norm.mp4"

    # S5a: wide establishing (1.24x) -> shop fascia (1.42x) -> rate card + booking form (1.52x) -> pull out (1.25x)
    poses_a = [
        (0.00, 0.85, 0.50, 0.403, 1.24),
        (1.55, 2.90, 0.46, 0.26, 1.42),
        (3.65, 6.20, 0.50, 0.43, 1.52),
        (6.80, 7.60, 0.50, 0.45, 1.52),
        (8.25, a_dur, 0.50, 0.40, 1.25),
    ]
    vf_a = ",".join(
        [
            f"trim=start={a_start:.3f}:duration={min(a_actual_avail, a_dur * a_pts):.3f}",
            f"setpts=(PTS-STARTPTS)/{a_pts:.4f}",
            "fps=30",
            _zoompan_filter(poses_a),
            f"trim=duration={a_dur:.3f}",
            "setpts=PTS-STARTPTS",
            "setsar=1",
        ]
    )
    _apply_overlays_and_encode(
        s5a_path,
        vf_a,
        seg_a,
        [
            (0.0, 3.60, chips_map[("BOXLITE", "Live shop page · Machine-readable prices & MCP")]),
            (3.60, a_dur + 0.1, chips_map[("BOXLITE", "Rate card & booking form · Never auto-confirms")]),
        ],
        None,
    )

    # S5b: wide establishing (1.24x) -> Wellknown listing header (1.52x) -> endpoints/evidence (1.52x)
    poses_b = [
        (0.00, 0.85, 0.50, 0.403, 1.24),
        (1.60, 5.00, 0.495, 0.28, 1.52),
        (5.75, b_dur, 0.495, 0.38, 1.52),
    ]
    vf_b = ",".join(
        [
            f"trim=start={b_start:.3f}:duration={min(b_actual_avail, b_dur * b_pts):.3f}",
            f"setpts=(PTS-STARTPTS)/{b_pts:.4f}",
            "fps=30",
            _zoompan_filter(poses_b),
            f"trim=duration={b_dur:.3f}",
            "setpts=PTS-STARTPTS",
            "setsar=1",
        ]
    )
    _apply_overlays_and_encode(
        s5b_path,
        vf_b,
        seg_b,
        [(0.0, b_dur + 0.1, chips_map[("WELLKNOWN", "Listed & claim-verified in the AI agent directory")])],
        None,
    )

    a_len = ffprobe_duration(seg_a)
    offset = max(0.5, a_len - xf)
    out = CLIPS_DIR / "S5.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(seg_a),
            "-i",
            str(seg_b),
            "-filter_complex",
            f"[0:v][1:v]xfade=transition=fade:duration={xf}:offset={offset:.3f},trim=duration={target_dur:.3f},setpts=PTS-STARTPTS,format=yuv420p[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "16",
            "-r",
            "30",
            str(out),
        ],
        check=True,
    )
    print(f"Built S5 -> {out} ({ffprobe_duration(out):.3f}s vs target {target_dur:.3f}s)")


def _evt_map(events: list[dict]) -> dict[str, float]:
    return {e["event"]: float(e["t"]) for e in events}


def _render_segments_clip(
    scene_id: str,
    src_video: Path,
    segments: list[dict],
    target_dur: float,
    out_path: Path,
) -> dict:
    """
    Each segment dict:
      {label, start, end, target_out, speed_badge (bool), hold_tail_s (float),
       poses: list[(t0, t1, cx, cy, z)], chips: list[(t0, t1, kicker, text)]}
    """
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    src_dur = ffprobe_duration(src_video)
    seg_files: list[Path] = []
    report_segs: list[dict] = []
    badge_cache: dict[int, Path] = {}

    all_chip_specs = [(k, t) for seg in segments for (_a, _b, k, t) in seg.get("chips", [])]
    chips_map = make_caption_chip_pngs(all_chip_specs)

    for idx, seg in enumerate(segments):
        s0 = max(0.0, min(src_dur - 0.1, seg["start"]))
        s1 = max(s0 + 0.1, min(src_dur, seg["end"]))
        raw_d = s1 - s0
        hold_tail = max(0.0, float(seg.get("hold_tail_s", 0.0)))
        out_d = max(0.3, seg["target_out"])
        play_d = max(0.2, out_d - hold_tail)
        speed = raw_d / play_d
        badge = seg.get("speed_badge", False) and speed >= 1.8

        parts = [
            f"trim=start={s0:.3f}:end={s1:.3f}",
            "setpts=PTS-STARTPTS",
            f"setpts=PTS/{speed:.5f}",
            "fps=30",
        ]
        if hold_tail > 0.01:
            parts.append(f"tpad=stop_mode=clone:stop_duration={hold_tail + 0.2:.3f}")
        parts.append(_zoompan_filter(seg["poses"]))
        parts.extend([f"trim=duration={out_d:.3f}", "setpts=PTS-STARTPTS", "setsar=1"])
        vf = ",".join(parts)

        seg_mp4 = TMP_DIR / f"{scene_id}_seg{idx}.mp4"
        badge_png = None
        if badge:
            mult = max(2, int(round(speed)))
            if mult not in badge_cache:
                badge_cache[mult] = make_speed_badge_png(mult)
            badge_png = badge_cache[mult]

        seg_chips = [(a, b, chips_map[(k, t)]) for (a, b, k, t) in seg.get("chips", [])]
        _apply_overlays_and_encode(src_video, vf, seg_mp4, seg_chips, badge_png)

        seg_files.append(seg_mp4)
        report_segs.append(
            {
                "label": seg.get("label", f"seg{idx}"),
                "raw_start": round(s0, 2),
                "raw_end": round(s1, 2),
                "raw_dur": round(raw_d, 2),
                "out_dur": round(out_d, 2),
                "hold_tail_s": round(hold_tail, 2),
                "speed": round(speed, 2),
                "badge": badge,
            }
        )

    concat_txt = TMP_DIR / f"{scene_id}_concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_files), encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_txt),
            "-vf",
            f"tpad=stop_mode=clone:stop_duration=1.0,trim=duration={target_dur:.3f},setpts=PTS-STARTPTS,fps=30,format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "16",
            "-r",
            "30",
            str(out_path),
        ],
        check=True,
    )
    final_dur = ffprobe_duration(out_path)
    print(f"Built {scene_id} -> {out_path} ({final_dur:.3f}s vs target {target_dur:.3f}s)")
    return {"scene": scene_id, "target_dur": target_dur, "final_dur": final_dur, "segments": report_segs}


def render_s4(target_dur: float) -> dict:
    m = json.loads((RAW_DIR / "s4_timings.json").read_text(encoding="utf-8"))
    src = Path(m["video"])
    ev = _evt_map(m["events"])

    t_ready = ev["ready"]
    t_photo = ev["click_send_demo_photo"]
    t_gem_reply = ev["gemini_reply_received"]
    t_q1 = ev["click_quick_1_approve"]
    t_stg_start = ev["staging_wait_start"]
    t_live = ev["pipeline_live"]
    t_end = ev["end"]

    s0_end = max(t_ready + 1.0, min(t_gem_reply - 0.1, t_photo + 1.1))
    s0_raw = s0_end - t_ready
    s0_out = 6.30
    s0_hold = max(0.0, s0_out - s0_raw)

    s1_end = min(t_q1 - 0.3, t_gem_reply + 1.3)
    s1_raw = max(0.5, s1_end - s0_end)
    s1_out = 5.80
    s1_hold = max(0.0, s1_out - s1_raw)

    s2_end = t_stg_start
    s2_raw = max(1.0, s2_end - s1_end)
    s2_out = 9.80
    s2_hold = max(0.0, s2_out - s2_raw)

    s3_end = max(t_stg_start + 1.0, t_live - 0.4)
    s3_out = 12.30

    s4_raw = t_end - s3_end
    s4_out = target_dur - (s0_out + s1_out + s2_out + s3_out)
    s4_hold = max(0.0, s4_out - s4_raw)

    segments = [
        {
            "label": "send_demo_photo",
            "start": t_ready,
            "end": s0_end,
            "target_out": s0_out,
            "hold_tail_s": s0_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.85, 0.50, 0.403, 1.24),
                (1.50, 2.15, 0.35, 0.47, 1.75),
                (2.90, s0_out, 0.695, 0.45, 1.75),
            ],
            "chips": [(0.0, s0_out + 0.1, "OWNER SETUP", "Send one photo of the printed rate card")],
        },
        {
            "label": "gemini_19_services",
            "start": s0_end,
            "end": s1_end,
            "target_out": s1_out,
            "hold_tail_s": s1_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.00, 0.695, 0.45, 1.75),
                (0.70, s1_out, 0.695, 0.44, 2.00),
            ],
            "chips": [(0.0, s1_out + 0.1, "GEMINI VISION", "19 services extracted — Reply 1 to approve")],
        },
        {
            "label": "approve_1_and_rules_0",
            "start": s1_end,
            "end": s2_end,
            "target_out": s2_out,
            "hold_tail_s": s2_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.00, 0.695, 0.44, 2.00),
                (0.65, 4.45, 0.695, 0.53, 2.00),
                (5.25, s2_out, 0.50, 0.26, 1.58),
            ],
            "chips": [(0.0, s2_out + 0.1, "WHATSAPP SETUP", "Owner confirms reading · Choosing default rules (0)")],
        },
        {
            "label": "wait_sandcovery_4x",
            "start": s2_end,
            "end": s3_end,
            "target_out": s3_out,
            "hold_tail_s": 0.0,
            "speed_badge": True,
            "poses": [
                (0.00, 0.85, 0.50, 0.26, 1.58),
                (1.60, 4.50, 0.36, 0.45, 1.78),
                (10.50, s3_out, 0.36, 0.48, 1.78),
            ],
            "chips": [
                (0.0, 1.50, "SANDCOVERY", "Generating rules code & booting isolated sandbox..."),
                (1.50, s3_out + 0.1, "SANDCOVERY STAGING", "Running 7 security & concurrency checks..."),
            ],
        },
        {
            "label": "report_7of7_and_live",
            "start": s3_end,
            "end": t_end,
            "target_out": s4_out,
            "hold_tail_s": s4_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.00, 0.36, 0.48, 1.78),
                (0.65, 5.20, 0.36, 0.42, 1.82),
                (5.95, s4_out, 0.50, 0.403, 1.24),
            ],
            "chips": [
                (0.0, 5.40, "SANDCOVERY 7/7 PASSED", "All 7 checks verified · Live on BoxLite & Wellknown"),
                (5.40, s4_out + 0.1, "LIVE", "6/6 pipeline stages complete"),
            ],
        },
    ]
    return _render_segments_clip("S4", src, segments, target_dur, CLIPS_DIR / "S4.mp4")


def render_s6(target_dur: float) -> dict:
    m = json.loads((RAW_DIR / "s6_timings.json").read_text(encoding="utf-8"))
    src = Path(m["video"])
    ev = _evt_map(m["events"])

    t_ready = ev["ready"]
    t_sw = ev["stream_wait_start"]
    t_held = ev["booking_held"]
    t_q1 = ev["click_quick_1_confirm"]
    t_conf = ev["confirmed_and_receipt"]
    t_end = ev["end"]

    # Split Seg 0 into 0a (request field + Ask button held during narration) and 0b (click + scroll to stream)
    s0a_end = min(t_sw - 0.5, ev["click_ask_caller"] - 0.18)
    s0a_raw = max(0.5, s0a_end - t_ready)
    s0a_out = 9.40
    s0a_hold = max(0.0, s0a_out - s0a_raw)

    s0b_end = t_sw
    s0b_raw = max(0.5, s0b_end - s0a_end)
    s0b_out = 2.10
    s0b_hold = max(0.0, s0b_out - s0b_raw)

    s1a_end = max(s0b_end + 1.0, t_held - 0.8)
    s1a_raw = s1a_end - s0b_end
    use_3x = s1a_raw >= 12.0
    s1a_out = 9.15 if use_3x else min(8.0, s1a_raw)

    s1b_end = min(t_q1 - 0.4, t_held + 1.3)
    s1b_raw = max(0.5, s1b_end - s1a_end)
    s1b_out = 16.50 - s1a_out
    s1b_hold = max(0.0, s1b_out - s1b_raw)

    s2_end = min(t_conf - 0.2, t_q1 + 1.1)
    s2_raw = s2_end - s1b_end
    s2_out = 5.50
    s2_hold = max(0.0, s2_out - s2_raw)

    s3_raw = t_end - s2_end
    s3_out = target_dur - (s0a_out + s0b_out + s1a_out + s1b_out + s2_out)
    s3_hold = max(0.0, s3_out - s3_raw)

    segments = [
        {
            "label": "customer_request_field",
            "start": t_ready,
            "end": s0a_end,
            "target_out": s0a_out,
            "hold_tail_s": s0a_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 1.00, 0.50, 0.395, 1.26),
                (1.75, s0a_out, 0.53, 0.32, 1.80),
            ],
            "chips": [(0.0, s0a_out + 0.1, "CALLER AGENT", "Customer asks: Men's haircut near Indiranagar tomorrow 6pm under ₹400")],
        },
        {
            "label": "click_ask_and_scroll",
            "start": s0a_end,
            "end": s0b_end,
            "target_out": s0b_out,
            "hold_tail_s": s0b_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.85, 0.53, 0.32, 1.80),
                (1.65, s0b_out, 0.36, 0.41, 1.72),
            ],
            "chips": [(0.0, s0b_out + 0.1, "CALLER AGENT", "Customer asks: Men's haircut near Indiranagar tomorrow 6pm under ₹400")],
        },
        {
            "label": "wait_wellknown_mcp_3x",
            "start": s0b_end,
            "end": s1a_end,
            "target_out": s1a_out,
            "hold_tail_s": 0.0,
            "speed_badge": use_3x,
            "poses": [(0.00, s1a_out, 0.36, 0.41, 1.72)],
            "chips": [
                (0.0, 4.20, "WELLKNOWN + MCP", "Searching Wellknown directory & connecting via MCP..."),
                (4.20, s1a_out + 0.1, "MCP TOOLS", "Calling list_services → get_price → check_slots → request_booking"),
            ],
        },
        {
            "label": "booking_held_at_300",
            "start": s1a_end,
            "end": s1b_end,
            "target_out": s1b_out,
            "hold_tail_s": s1b_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.00, 0.36, 0.41, 1.72),
                (0.65, 6.40, 0.36, 0.44, 1.82),
                (7.15, s1b_out, 0.50, 0.403, 1.24),
            ],
            "chips": [(0.0, s1b_out + 0.1, "HOLD CREATED", "Booking held at ₹300 · Never auto-confirms")],
        },
        {
            "label": "whatsapp_alert_tap_1",
            "start": s1b_end,
            "end": s2_end,
            "target_out": s2_out,
            "hold_tail_s": s2_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.00, 0.50, 0.403, 1.24),
                (0.70, s2_out, 0.695, 0.455, 2.00),
            ],
            "chips": [(0.0, s2_out + 0.1, "OWNER WHATSAPP", "One WhatsApp alert arrives · Owner taps 1")],
        },
        {
            "label": "confirmed_and_receipt",
            "start": s2_end,
            "end": t_end,
            "target_out": s3_out,
            "hold_tail_s": s3_hold,
            "speed_badge": False,
            "poses": [
                (0.00, 0.00, 0.695, 0.455, 2.00),
                (0.70, 3.00, 0.36, 0.44, 1.82),
                (3.75, 8.10, 0.697, 0.45, 1.85),
                (8.85, s3_out, 0.50, 0.38, 1.24),
            ],
            "chips": [
                (0.0, 3.60, "SIGNED RECEIPT", "Two-party Ed25519 receipt logged on Wellknown"),
                (3.60, s3_out + 0.1, "CONFIRMED · ₹300", "No phone call · No made-up price"),
            ],
        },
    ]
    return _render_segments_clip("S6", src, segments, target_dur, CLIPS_DIR / "S6.mp4")


def main() -> None:
    meta = json.loads(AUDIO_META.read_text(encoding="utf-8"))
    scenes = meta["scenes"]
    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    summary = {}
    if target in ("all", "s5"):
        render_s5(scenes["S5"]["scene_duration_s"])
    if target in ("all", "s4"):
        summary["S4"] = render_s4(scenes["S4"]["scene_duration_s"])
    if target in ("all", "s6"):
        summary["S6"] = render_s6(scenes["S6"]["scene_duration_s"])
    if summary:
        sum_path = BUILD_DIR / "speed_cut_summary.json"
        existing = json.loads(sum_path.read_text(encoding="utf-8")) if sum_path.is_file() else {}
        existing.update(summary)
        sum_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
