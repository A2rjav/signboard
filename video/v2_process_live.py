"""Process S3 (onboarding) and S4 (MCP connector + owner WhatsApp + 45s expiry) into 1920x1080 30fps clips."""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
AUDIO_META = BUILD_DIR / "v2_audio" / "narration_meta.json"
RAW_DIR = BUILD_DIR / "v2_raw"
CLIPS_DIR = BUILD_DIR / "v2_clips"
TMP_DIR = BUILD_DIR / "v2_live_tmp"

PERMANENT_CORNER_TEXT = "Demo shop · owner played by a team member"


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


def make_corner_badge_png() -> Path:
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TMP_DIR / "corner_demo_badge.png"
    html = f"""<!DOCTYPE html><html><body style="margin:0;padding:4px;background:transparent;">
<div id="b" style="display:inline-flex;align-items:center;gap:8px;padding:7px 14px;border-radius:8px;
background:rgba(38,23,17,0.88);border:1.5px solid #F5A511;color:#FCEFE3;
font-family:'Geist','Segoe UI',sans-serif;font-size:17px;font-weight:600;letter-spacing:0.01em;">
  <span style="width:8px;height:8px;border-radius:50%;background:#F5B316;display:inline-block;"></span>
  <span>{html_lib.escape(PERMANENT_CORNER_TEXT)}</span>
</div></body></html>"""
    hp = TMP_DIR / "corner_demo_badge.html"
    hp.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        pg = b.new_page(viewport={"width": 600, "height": 100}, device_scale_factor=1)
        pg.goto(hp.as_uri())
        pg.locator("#b").screenshot(path=str(out), omit_background=True)
        b.close()
    return out


def make_speed_badge_png(mult: int) -> Path:
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TMP_DIR / f"speed_badge_{mult}x.png"
    html = f"""<!DOCTYPE html><html><body style="margin:0;padding:8px;background:transparent;">
<div id="b" style="display:inline-flex;align-items:center;gap:8px;padding:10px 18px;border-radius:10px;
background:#2B1912;border:2px solid #261711;box-shadow:4px 4px 0 #F5A511;
color:#F5B316;font-family:'Segoe UI',sans-serif;font-size:24px;font-weight:700;letter-spacing:0.03em;">
&#9654;&#9654; {mult}&times;
</div></body></html>"""
    hp = TMP_DIR / f"badge_{mult}x.html"
    hp.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        pg = b.new_page(viewport={"width": 320, "height": 120}, device_scale_factor=1)
        pg.goto(hp.as_uri())
        pg.locator("#b").screenshot(path=str(out), omit_background=True)
        b.close()
    return out


def make_caption_chip_pngs(specs: list[tuple[str, str]]) -> dict[tuple[str, str], Path]:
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
            hp = TMP_DIR / f"chip_{key}.html"
            html = f"""<!DOCTYPE html><html><body style="margin:0;padding:8px;background:transparent;">
<div id="chip" style="display:inline-flex;align-items:center;gap:12px;max-width:860px;padding:10px 18px;
border-radius:10px;background:linear-gradient(180deg,#3A2318 0%,#2B1912 100%);
border:2px solid #261711;box-shadow:4px 4px 0 #F5A511;color:#FCEFE3;
font-family:'Geist','Segoe UI',system-ui,sans-serif;font-size:20px;font-weight:600;line-height:1.3;">
  <span style="display:inline-block;padding:3px 9px;border-radius:6px;background:#F5B316;color:#261711;
  font-size:14px;font-weight:800;letter-spacing:0.06em;text-transform:uppercase;white-space:nowrap;">{html_lib.escape(kicker)}</span>
  <span>{html_lib.escape(text)}</span>
</div></body></html>"""
            hp.write_text(html, encoding="utf-8")
            pg.goto(hp.as_uri())
            pg.locator("#chip").screenshot(path=str(out), omit_background=True)
            out_map[(kicker, text)] = out
        b.close()
    return out_map


def _piecewise_cos_expr(keyframes: list[tuple[float, float, float]], t_var: str = "((on-1)/30)") -> str:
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
    corner_png: Path,
) -> None:
    inputs = ["-i", str(src_video), "-i", str(corner_png)]
    # Permanent corner caption at top-left (x=28, y=20)
    filter_parts = [f"[0:v]{base_vf}[vbase]", "[vbase][1:v]overlay=x=28:y=18[v0]"]
    cur = "[v0]"
    inp_idx = 2

    for idx, (t0, t1, chip_path) in enumerate(chips):
        inputs.extend(["-i", str(chip_path)])
        nxt = f"[vc{idx}]"
        filter_parts.append(
            f"{cur}[{inp_idx}:v]overlay=x=28:y=66:enable='between(t,{t0:.3f},{t1:.3f})'{nxt}"
        )
        cur = nxt
        inp_idx += 1

    if badge_png is not None:
        inputs.extend(["-i", str(badge_png)])
        nxt = "[vbadge]"
        filter_parts.append(f"{cur}[{inp_idx}:v]overlay=x=W-w-28:y=20{nxt}")
        cur = nxt

    filter_parts.append(f"{cur}format=yuv420p[vout]")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(filter_parts),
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


def _evt_map(events: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for e in events:
        k = e["event"]
        if k not in out:
            out[k] = float(e["t"])
    return out


def _render_segments_clip(
    scene_id: str,
    src_video: Path,
    segments: list[dict],
    target_dur: float,
    out_path: Path,
    corner_png: Path,
) -> dict:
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
        _apply_overlays_and_encode(src_video, vf, seg_mp4, seg_chips, badge_png, corner_png)

        seg_files.append(seg_mp4)
        report_segs.append(
            {
                "label": seg.get("label", f"seg{idx}"),
                "raw_start": round(s0, 2),
                "raw_end": round(s1, 2),
                "raw_dur": round(raw_d, 2),
                "out_dur": round(out_d, 2),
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


def render_s3(target_dur: float, corner_png: Path) -> dict:
    m = json.loads((RAW_DIR / "s3_timings.json").read_text(encoding="utf-8"))
    src = Path(m["video"])
    ev = _evt_map(m["events"])

    t_ready = ev["ready"]
    t_ext = ev["prices_extracted"]
    t_rc = ev["rules_confirm_sending"]
    t_rb = ev["readback_wait_start"]
    t_live = ev["youre_live_shown"]
    t_end = ev["end"]

    # Distribute S3 target_dur cleanly across 4 phases (keeping phone mirror + "WhatsApp simulator" header visible)
    s0_out = round(target_dur * 0.25, 2)  # Hinglish + photo -> 19 prices
    s1_out = round(target_dur * 0.16, 2)  # Reply 1 + Reply 1
    s2_out = round(target_dur * 0.21, 2)  # Read-back test running (sped up with badge)
    s3_out = round(target_dur - (s0_out + s1_out + s2_out), 2)  # Disagreements -> 1=350, 2=open -> You're live

    s0_end = min(t_ext + 1.2, t_rc - 0.5)
    s0_raw = max(0.5, s0_end - t_ready)

    s1_end = t_rc + 0.3
    s1_raw = max(0.5, s1_end - s0_end)

    s2_end = max(s1_end + 1.0, t_rb - 0.3)

    s3_raw = max(0.5, t_end - s2_end)

    segments = [
        {
            "label": "hinglish_and_19_prices",
            "start": t_ready,
            "end": s0_end,
            "target_out": s0_out,
            "hold_tail_s": max(0.0, s0_out - s0_raw),
            "speed_badge": False,
            # Keep cx=0.695, cy=0.520, z=1.48 so entire phone frame + "WhatsApp simulator (in-browser)" header stays in view above subtitles
            "poses": [
                (0.00, 0.80, 0.55, 0.48, 1.18),
                (1.50, s0_out, 0.695, 0.520, 1.48),
            ],
            "chips": [
                (0.0, 4.5, "HINGLISH RULES", "Owner sends Hinglish rules + rate-card photo"),
                (4.5, s0_out + 0.1, "EXTRACTED", "19 services & prices read from card"),
            ],
        },
        {
            "label": "owner_replies_1_1",
            "start": s0_end,
            "end": s1_end,
            "target_out": s1_out,
            "hold_tail_s": max(0.0, s1_out - s1_raw),
            "speed_badge": False,
            "poses": [(0.00, s1_out, 0.695, 0.520, 1.50)],
            "chips": [(0.0, s1_out + 0.1, "OWNER CONFIRMS", "Replies 1 to prices & 1 to keep rules")],
        },
        {
            "label": "readback_test_running_sped_up",
            "start": s1_end,
            "end": s2_end,
            "target_out": s2_out,
            "hold_tail_s": 0.0,
            "speed_badge": True,
            "poses": [(0.00, s2_out, 0.695, 0.520, 1.48)],
            "chips": [(0.0, s2_out + 0.1, "READ-BACK TEST", "Testing 10 awkward boundary bookings...")],
        },
        {
            "label": "disagreements_settled_and_live",
            "start": s2_end,
            "end": t_end,
            "target_out": s3_out,
            "hold_tail_s": max(0.0, s3_out - s3_raw),
            "speed_badge": False,
            "poses": [
                (0.00, s3_out - 2.4, 0.695, 0.520, 1.52),
                (s3_out - 1.8, s3_out, 0.52, 0.42, 1.25),
            ],
            "chips": [
                (0.0, max(1.0, s3_out - 4.5), "OWNER SETTLES", "Cannot skip · replies 1=350 and 2=open"),
                (max(1.0, s3_out - 4.5), s3_out + 0.1, "LIVE · DATED", "You're live (10/10 checked, 2026-12-23)"),
            ],
        },
    ]
    return _render_segments_clip("S3", src, segments, target_dur, CLIPS_DIR / "S3.mp4", corner_png)


def render_mcp_terminal_clip(dur: float, out_mp4: Path, corner_png: Path) -> None:
    """Render a plain terminal-style card built from the REAL JSON-RPC trace to http://127.0.0.1:8801/mcp."""
    trace = json.loads((RAW_DIR / "s4_mcp_trace.json").read_text(encoding="utf-8"))
    fs = next(t for t in trace if t["step"] == "find_shops")
    rb1 = next(t for t in trace if t["step"] == "request_booking_1")

    fs_req = json.dumps(fs["request"], indent=2)
    fs_parsed = fs["parsed"]
    # Format real JSON fields cleanly for terminal readability
    fs_summary = {
        "resolved_when": fs_parsed["resolved_when"],
        "matching_shops": [
            {
                "slug": s["slug"],
                "quoted_price_inr": s["quoted_price_inr"],
                "breakdown": s["breakdown"],
            }
            for s in fs_parsed["matching_shops"]
        ],
        "skipped_shops": [
            s for s in fs_parsed["skipped_shops"] if s["slug"] == "kora-cuts-indiranagar"
        ]
        + [{"other_skipped": [s["slug"] for s in fs_parsed["skipped_shops"] if s["slug"] != "kora-cuts-indiranagar"]}],
    }
    fs_res_str = json.dumps(fs_summary, indent=2, ensure_ascii=False)
    rb1_req = json.dumps(rb1["request"], indent=2)
    rb1_res = json.dumps(rb1["parsed"], indent=2, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/>
<style>
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ width: 1920px; height: 1080px; overflow: hidden; background: #181310; color: #F7EFE6;
  font-family: "Consolas", "Geist Mono", monospace; }}
.wrap {{ width: 1920px; height: 1080px; padding: 72px 54px 168px 54px; display: flex; flex-direction: column; gap: 18px; }}
.term-head {{ display: flex; justify-content: space-between; align-items: center; padding: 12px 20px;
  background: #261E19; border: 2px solid #F5A511; border-radius: 12px; }}
.term-title {{ font-size: 22px; font-weight: 700; color: #F5B316; }}
.term-sub {{ font-size: 18px; color: #CDB3A1; }}
.cols {{ display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 22px; flex: 1; min-height: 0; }}
.pane {{ background: #110E0C; border: 2px solid #3D2E24; border-radius: 12px; padding: 18px 22px;
  display: flex; flex-direction: column; gap: 10px; overflow: hidden; }}
.cmd {{ color: #F5B316; font-size: 18px; font-weight: 700; }}
pre {{ font-size: 15.5px; line-height: 1.38; color: #EDE0D4; white-space: pre-wrap; word-break: break-word; }}
.hl {{ background: rgba(245, 165, 17, 0.16); border-left: 3px solid #F5A511; padding-left: 8px; }}
.opacity0 {{ opacity: 0; transition: none; }}
</style></head><body>
<div class="wrap">
  <div class="term-head">
    <div class="term-title">POST http://127.0.0.1:8801/mcp &middot; Real JSON-RPC tools/call</div>
    <div class="term-sub">Customer ask: gents haircut under Rs 400 near Indiranagar, Sat 6 pm</div>
  </div>
  <div class="cols">
    <div class="pane" id="pane1">
      <div class="cmd">$ mcp tools/call find_shops</div>
      <pre>{html_lib.escape(fs_req)}</pre>
      <div class="cmd" style="color:#6EE7B7;margin-top:4px;">&larr; 200 OK (real response)</div>
      <pre>{html_lib.escape(fs_res_str)}</pre>
    </div>
    <div class="pane" id="pane2">
      <div class="cmd">$ mcp tools/call request_booking</div>
      <pre>{html_lib.escape(rb1_req)}</pre>
      <div class="cmd" style="color:#6EE7B7;margin-top:4px;">&larr; 200 OK (hold created)</div>
      <pre>{html_lib.escape(rb1_res)}</pre>
    </div>
  </div>
</div>
<script>
window.__setVideoTime = function(t) {{
  document.getElementById('pane1').style.opacity = Math.min(1, t / 0.4);
  document.getElementById('pane2').style.opacity = Math.min(1, Math.max(0.15, (t - 7.5) / 0.5));
}};
</script>
</body></html>"""

    hp = TMP_DIR / "s4_mcp_terminal.html"
    hp.write_text(html, encoding="utf-8")
    raw_term = TMP_DIR / "s4_mcp_terminal_raw.mp4"

    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        pg.goto(hp.as_uri(), wait_until="load")
        fps = 30
        total_frames = int(round(dur * fps))
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "image2pipe", "-vcodec", "png", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", "-r", str(fps),
            str(raw_term),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        assert proc.stdin is not None
        for i in range(total_frames):
            pg.evaluate(f"window.__setVideoTime({i / fps:.4f})")
            proc.stdin.write(pg.screenshot(type="png"))
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("terminal ffmpeg failed")
        b.close()

    _apply_overlays_and_encode(raw_term, "null", out_mp4, [], None, corner_png)


def render_s4(target_dur: float, corner_png: Path) -> dict:
    m = json.loads((RAW_DIR / "s4_timings.json").read_text(encoding="utf-8"))
    src = Path(m["video"])
    ev = _evt_map(m["events"])

    # Allocate time: Part A (real MCP JSON-RPC terminal card) + Part B (live Hub WhatsApp simulator: A1 yes + A2 45s expiry)
    term_dur = round(target_dur * 0.41, 2)
    hub_dur = round(target_dur - term_dur, 2)

    term_mp4 = TMP_DIR / "s4_partA_terminal.mp4"
    render_mcp_terminal_clip(term_dur, term_mp4, corner_png)

    hub_mp4 = TMP_DIR / "s4_partB_hub.mp4"
    t_a1 = max(0.0, ev["a1_alert_shown"] - 0.5)
    t_a2 = ev["a2_alert_shown"]
    t_exp = ev["a2_expired_shown"]
    t_end = ev["end"]

    # Sub-segments of Hub recording:
    # 0: A1 alert -> A1 yes -> A1 confirmed
    seg0_end = min(ev["booking_2_requested"] - 0.2, ev["a1_confirmed_shown"] + 1.4)
    seg0_out = round(hub_dur * 0.42, 2)
    seg0_raw = max(0.5, seg0_end - t_a1)

    # 1: A2 alert -> 45s expiry wait (sped up with badge!)
    seg1_end = max(t_a2 + 1.0, t_exp - 0.4)
    seg1_out = round(hub_dur * 0.34, 2)

    # 2: Hold expired + slot released + live bookings ledger
    seg2_out = round(hub_dur - (seg0_out + seg1_out), 2)
    seg2_raw = max(0.5, t_end - seg1_end)

    hub_segs = [
        {
            "label": "a1_confirm",
            "start": t_a1,
            "end": seg0_end,
            "target_out": seg0_out,
            "hold_tail_s": max(0.0, seg0_out - seg0_raw),
            "speed_badge": False,
            "poses": [(0.00, seg0_out, 0.695, 0.520, 1.50)],
            "chips": [(0.0, seg0_out + 0.1, "OWNER CONFIRMS A1", "Short code A1 · owner replies 'A1 yes'")],
        },
        {
            "label": "a2_hold_45s_wait_sped_up",
            "start": t_a2,
            "end": seg1_end,
            "target_out": seg1_out,
            "hold_tail_s": 0.0,
            "speed_badge": True,
            "poses": [(0.00, seg1_out, 0.695, 0.520, 1.48)],
            "chips": [(0.0, seg1_out + 0.1, "HOLD EXPIRY", "45 s demo setting; default 15 min")],
        },
        {
            "label": "a2_expired_and_ledger",
            "start": seg1_end,
            "end": t_end,
            "target_out": seg2_out,
            "hold_tail_s": max(0.0, seg2_out - seg2_raw),
            "speed_badge": False,
            "poses": [
                (0.00, max(0.5, seg2_out - 2.6), 0.695, 0.520, 1.50),
                (max(0.5, seg2_out - 2.0), seg2_out, 0.68, 0.45, 1.25),
            ],
            "chips": [(0.0, seg2_out + 0.1, "SLOT RELEASED", "45 s demo setting; default 15 min")],
        },
    ]
    hub_rep = _render_segments_clip("S4_hub", src, hub_segs, hub_dur, hub_mp4, corner_png)

    # Concat Part A (terminal) + Part B (hub) using filter_complex so differing timebases never truncate
    out_mp4 = CLIPS_DIR / "S4.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(term_mp4),
            "-i", str(hub_mp4),
            "-filter_complex",
            f"[0:v]fps=30,settb=AVTB,setsar=1[v0];[1:v]fps=30,settb=AVTB,setsar=1[v1];"
            f"[v0][v1]concat=n=2:v=1:a=0,tpad=stop_mode=clone:stop_duration=1.0,"
            f"trim=duration={target_dur:.3f},setpts=PTS-STARTPTS,format=yuv420p[v]",
            "-map", "[v]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-r", "30",
            str(out_mp4),
        ],
        check=True,
    )
    final_dur = ffprobe_duration(out_mp4)
    print(f"Built S4 -> {out_mp4} ({final_dur:.3f}s vs target {target_dur:.3f}s)")
    return {"scene": "S4", "target_dur": target_dur, "final_dur": final_dur, "term_dur": term_dur, "hub": hub_rep}


def main() -> None:
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    meta = json.loads(AUDIO_META.read_text(encoding="utf-8"))
    scenes = meta["scenes"]
    corner_png = make_corner_badge_png()

    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    summary = {}
    if target in ("all", "s3"):
        summary["S3"] = render_s3(scenes["S3"]["scene_duration_s"], corner_png)
    if target in ("all", "s4"):
        summary["S4"] = render_s4(scenes["S4"]["scene_duration_s"], corner_png)
    if summary:
        (BUILD_DIR / "v2_live_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
