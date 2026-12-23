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


def make_message_card_pngs(specs: list[dict]) -> dict[str, Path]:
    """Render readable 'from the run' message cards for the right side of S3 and S4-hub."""
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out_map: dict[str, Path] = {}
    if not specs:
        return out_map
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        pg = b.new_page(viewport={"width": 1060, "height": 900}, device_scale_factor=1)
        for spec in specs:
            cid = spec["id"]
            kicker = spec["kicker"]
            sender = spec["sender"]
            text = spec["text"]
            is_dark = spec.get("dark", False)
            is_price_list = spec.get("price_list", False)

            out = TMP_DIR / f"msgcard_{cid}.png"
            hp = TMP_DIR / f"msgcard_{cid}.html"

            if is_price_list:
                lines = text.splitlines()
                head_line = lines[0] if lines else ""
                foot_line = lines[-1] if len(lines) > 1 else ""
                items = lines[1:-1] if len(lines) > 2 else []
                mid = (len(items) + 1) // 2
                col1 = "".join(f'<div class="pl-item">{html_lib.escape(x)}</div>' for x in items[:mid])
                col2 = "".join(f'<div class="pl-item">{html_lib.escape(x)}</div>' for x in items[mid:])
                body_html = (
                    f'<div class="pl-head">{html_lib.escape(head_line)}</div>'
                    f'<div class="pl-grid"><div>{col1}</div><div>{col2}</div></div>'
                    f'<div class="pl-foot">{html_lib.escape(foot_line)}</div>'
                )
            else:
                n_chars = len(text)
                n_lines = text.count("\n") + 1
                if n_lines >= 6 or n_chars > 260:
                    fsize = "23px"
                elif n_chars > 140:
                    fsize = "27px"
                else:
                    fsize = "32px"
                body_html = f'<div class="msg-body" style="font-size:{fsize};">{html_lib.escape(text)}</div>'

            bg_css = "linear-gradient(180deg,#3A2318 0%,#2B1912 100%)" if is_dark else "#FFFFFF"
            fg_css = "#FCEFE3" if is_dark else "#261711"
            muted_css = "#CDB3A1" if is_dark else "#75604F"
            border_col = "#F5A511" if is_dark else "#261711"
            shadow_col = "#F5A511" if not is_dark else "#C2410C"
            pill_bg = "rgba(245,179,22,0.16)" if is_dark else "#FFF3E2"
            pill_fg = "#F5B316" if is_dark else "#9A3412"
            pill_bd = "#F5A511" if is_dark else "#D8B892"

            html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"/><style>
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ background: transparent; padding: 10px; font-family: 'Geist','Segoe UI',system-ui,sans-serif; }}
#card {{
  width: 980px;
  padding: 28px 32px;
  border-radius: 18px;
  background: {bg_css};
  border: 2.5px solid {border_col};
  box-shadow: 7px 7px 0 {shadow_col};
  color: {fg_css};
}}
.hdr {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 14px;
  padding-bottom: 16px;
  margin-bottom: 18px;
  border-bottom: 1.5px solid {muted_css}44;
}}
.kicker {{
  display: inline-block;
  padding: 6px 14px;
  border-radius: 8px;
  background: #F5B316;
  color: #261711;
  border: 2px solid #261711;
  font-size: 17px;
  font-weight: 800;
  letter-spacing: 0.05em;
  text-transform: uppercase;
}}
.run-tag {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 5px 12px;
  border-radius: 8px;
  background: {pill_bg};
  border: 1.5px solid {pill_bd};
  color: {pill_fg};
  font-size: 16px;
  font-weight: 700;
}}
.msg-body {{
  line-height: 1.44;
  font-weight: 600;
  white-space: pre-wrap;
  word-break: break-word;
}}
.pl-head {{ font-size: 20px; font-weight: 800; margin-bottom: 12px; color: {fg_css}; }}
.pl-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 6px 24px; font-size: 17px; line-height: 1.38; font-weight: 600; }}
.pl-item {{ padding: 2px 0; border-bottom: 1px solid {muted_css}26; }}
.pl-foot {{ margin-top: 12px; font-size: 18px; font-weight: 700; color: {pill_fg}; }}
</style></head><body>
<div id="card">
  <div class="hdr">
    <span class="kicker">{html_lib.escape(kicker)}</span>
    <span class="run-tag">from the run &middot; {html_lib.escape(sender)}</span>
  </div>
  {body_html}
</div></body></html>"""
            hp.write_text(html, encoding="utf-8")
            pg.goto(hp.as_uri())
            pg.locator("#card").screenshot(path=str(out), omit_background=True)
            out_map[cid] = out
        b.close()
    return out_map


def _phone_crop_filter() -> str:
    """Crop the phone simulator (380x572 at x=1148,y=213) and scale 1.50x to 570x858 (~80% height)."""
    return "crop=380:572:1148:213,scale=570:858:flags=lanczos,setsar=1"


def _apply_phone_stage_and_encode(
    src_video: Path,
    seg_vf: str,
    out_mp4: Path,
    cards: list[tuple[float, float, Path]],
    badge_png: Path | None,
    corner_png: Path,
    out_dur: float,
) -> None:
    """Composite cropped phone (left-center) + 'from the run' message cards (right) on #FAF1E9 canvas."""
    inputs = ["-i", str(src_video), "-i", str(corner_png)]
    filter_parts = [
        f"color=c=#FAF1E9:s=1920x1080:r=30:d={out_dur + 0.5:.3f}[bg]",
        f"[0:v]{seg_vf}[vphone]",
        "[bg][vphone]overlay=x=190:y=76:shortest=1[v0]",
        "[v0][1:v]overlay=x=28:y=20[v1]",
    ]
    cur = "[v1]"
    inp_idx = 2

    for idx, (t0, t1, card_path) in enumerate(cards):
        inputs.extend(["-i", str(card_path)])
        nxt = f"[vc{idx}]"
        filter_parts.append(
            f"{cur}[{inp_idx}:v]overlay=x=835:y='max(96,(960-h)/2)':enable='between(t,{t0:.3f},{t1:.3f})'{nxt}"
        )
        cur = nxt
        inp_idx += 1

    if badge_png is not None:
        inputs.extend(["-i", str(badge_png)])
        nxt = "[vbadge]"
        filter_parts.append(f"{cur}[{inp_idx}:v]overlay=x=W-w-28:y=20{nxt}")
        cur = nxt

    filter_parts.append(f"{cur}trim=duration={out_dur:.3f},setpts=PTS-STARTPTS,format=yuv420p[vout]")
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


def _apply_overlays_and_encode(
    src_video: Path,
    base_vf: str,
    out_mp4: Path,
    chips: list[tuple[float, float, Path]],
    badge_png: Path | None,
    corner_png: Path,
) -> None:
    inputs = ["-i", str(src_video), "-i", str(corner_png)]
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

    all_card_specs: list[dict] = []
    for seg in segments:
        for (_a, _b, spec) in seg.get("cards", []):
            all_card_specs.append(spec)
    cards_map = make_message_card_pngs(all_card_specs)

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
        parts.append(_phone_crop_filter())
        parts.extend([f"trim=duration={out_d:.3f}", "setpts=PTS-STARTPTS"])
        vf = ",".join(parts)

        seg_mp4 = TMP_DIR / f"{scene_id}_seg{idx}.mp4"
        badge_png = None
        if badge:
            mult = max(2, int(round(speed)))
            if mult not in badge_cache:
                badge_cache[mult] = make_speed_badge_png(mult)
            badge_png = badge_cache[mult]

        seg_cards = [(a, b, cards_map[spec["id"]]) for (a, b, spec) in seg.get("cards", [])]
        _apply_phone_stage_and_encode(src_video, vf, seg_mp4, seg_cards, badge_png, corner_png, out_d)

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


def _msg_by_id(state_path: Path, msg_id: str) -> str:
    data = json.loads(state_path.read_text(encoding="utf-8"))
    for entry in data.get("mirror_log") or []:
        if entry.get("id") == msg_id:
            return entry["text"]
    raise KeyError(f"Message id {msg_id!r} not found in {state_path}")


def _load_run_messages() -> dict[str, str]:
    s3_state = RAW_DIR / "s3_state.json"
    s4_state = RAW_DIR / "s4_state.json"
    return {
        "s3_hinglish": _msg_by_id(s3_state, "542d021d0d"),
        "s3_prices": _msg_by_id(s3_state, "df766760a5"),
        "s3_rules_confirm": _msg_by_id(s3_state, "813bc8c28e"),
        "s3_readback_wait": _msg_by_id(s3_state, "69dcb88820"),
        "s3_readback_prompt": _msg_by_id(s3_state, "c943922d9b"),
        "s3_youre_live": _msg_by_id(s3_state, "6ae4d74dd0"),
        "s4_a1_alert": _msg_by_id(s4_state, "9c66f08e06"),
        "s4_a1_confirmed": _msg_by_id(s4_state, "d51390495d"),
        "s4_a2_alert": _msg_by_id(s4_state, "088474095e"),
        "s4_a2_expired": _msg_by_id(s4_state, "1528bcc77a"),
    }


def render_s3(target_dur: float, corner_png: Path, msgs: dict[str, str]) -> dict:
    m = json.loads((RAW_DIR / "s3_timings.json").read_text(encoding="utf-8"))
    src = Path(m["video"])
    ev = _evt_map(m["events"])

    t_ready = ev["ready"]
    t_ext = ev["prices_extracted"]
    t_rc = ev["rules_confirm_sending"]
    t_rb = ev["readback_wait_start"]
    t_live = ev["youre_live_shown"]
    t_pipe = ev.get("pipeline_track_shown", ev["end"])
    # Cut before the 700ms smooth scroll to #hero-pipeline-track begins so the stationary, highlighted "You're live" frame holds cleanly
    t_end = min(t_pipe - 1.0, t_live + 2.4, ev["end"])

    # Distribute S3 target_dur cleanly across 4 phases (phone framed at ~80% height, header always visible)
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
    live_switch = round(max(1.0, t_live - s2_end), 2)

    segments = [
        {
            "label": "hinglish_and_19_prices",
            "start": t_ready,
            "end": s0_end,
            "target_out": s0_out,
            "hold_tail_s": max(0.0, s0_out - s0_raw),
            "speed_badge": False,
            "cards": [
                (
                    0.0,
                    4.2,
                    {
                        "id": "s3_hinglish",
                        "kicker": "HINGLISH RULES",
                        "sender": "Owner -> Signboard",
                        "text": msgs["s3_hinglish"],
                    },
                ),
                (
                    4.2,
                    s0_out + 0.1,
                    {
                        "id": "s3_prices",
                        "kicker": "19 PRICES EXTRACTED",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s3_prices"],
                        "price_list": True,
                    },
                ),
            ],
        },
        {
            "label": "owner_replies_1_1",
            "start": s0_end,
            "end": s1_end,
            "target_out": s1_out,
            "hold_tail_s": max(0.0, s1_out - s1_raw),
            "speed_badge": False,
            "cards": [
                (
                    0.0,
                    s1_out + 0.1,
                    {
                        "id": "s3_rules_confirm",
                        "kicker": "OWNER CONFIRMS",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s3_rules_confirm"],
                    },
                ),
            ],
        },
        {
            "label": "readback_test_running_sped_up",
            "start": s1_end,
            "end": s2_end,
            "target_out": s2_out,
            "hold_tail_s": 0.0,
            "speed_badge": True,
            "cards": [
                (
                    0.0,
                    s2_out + 0.1,
                    {
                        "id": "s3_readback_wait",
                        "kicker": "READ-BACK TEST",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s3_readback_wait"],
                        "dark": True,
                    },
                ),
            ],
        },
        {
            "label": "disagreements_settled_and_live",
            "start": s2_end,
            "end": t_end,
            "target_out": s3_out,
            "hold_tail_s": max(0.0, s3_out - s3_raw),
            "speed_badge": False,
            "cards": [
                (
                    0.0,
                    live_switch,
                    {
                        "id": "s3_readback_prompt",
                        "kicker": "2 TO CONFIRM · CANNOT SKIP",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s3_readback_prompt"],
                    },
                ),
                (
                    live_switch,
                    s3_out + 0.1,
                    {
                        "id": "s3_youre_live",
                        "kicker": "LIVE · DATED APPROVAL",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s3_youre_live"],
                        "dark": True,
                    },
                ),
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
  document.getElementById('pane2').style.opacity = Math.min(1, Math.max(0.15, (t - {dur * 0.58:.2f}) / 0.5));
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


def render_s4(target_dur: float, corner_png: Path, msgs: dict[str, str]) -> dict:
    m = json.loads((RAW_DIR / "s4_timings.json").read_text(encoding="utf-8"))
    src = Path(m["video"])
    ev = _evt_map(m["events"])

    # Allocate time: Part A (real MCP JSON-RPC terminal card) + Part B (live Hub WhatsApp simulator: A1 yes + A2 45s expiry)
    term_dur = round(target_dur * 0.55, 2)
    hub_dur = round(target_dur - term_dur, 2)

    term_mp4 = TMP_DIR / "s4_partA_terminal.mp4"
    render_mcp_terminal_clip(term_dur, term_mp4, corner_png)

    hub_mp4 = TMP_DIR / "s4_partB_hub.mp4"
    t_a1 = max(0.0, ev["a1_alert_shown"] - 0.5)
    t_a1_conf = ev["a1_confirmed_shown"]
    t_a2 = ev["a2_alert_shown"]
    t_exp = ev["a2_expired_shown"]
    t_ledger = ev.get("bookings_ledger_shown", ev["end"])
    # Cut before the 650ms smooth scroll to #panel-bookings begins so the stationary, highlighted "A2: Hold expired" frame holds cleanly
    t_end = min(t_ledger - 0.9, t_exp + 2.0, ev["end"])

    # Sub-segments of Hub recording (phone stays stationary, header always visible):
    seg0_end = min(ev["booking_2_requested"] - 0.2, t_a1_conf + 1.4)
    seg0_out = round(hub_dur * 0.42, 2)
    seg0_raw = max(0.5, seg0_end - t_a1)
    a1_switch = round(max(0.8, t_a1_conf - t_a1), 2)

    seg1_end = max(t_a2 + 1.0, t_exp - 0.4)
    seg1_out = round(hub_dur * 0.34, 2)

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
            "cards": [
                (
                    0.0,
                    a1_switch,
                    {
                        "id": "s4_a1_alert",
                        "kicker": "SHORT CODE A1",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s4_a1_alert"],
                    },
                ),
                (
                    a1_switch,
                    seg0_out + 0.1,
                    {
                        "id": "s4_a1_confirmed",
                        "kicker": "OWNER CONFIRMS A1",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s4_a1_confirmed"],
                        "dark": True,
                    },
                ),
            ],
        },
        {
            "label": "a2_hold_45s_wait_sped_up",
            "start": t_a2,
            "end": seg1_end,
            "target_out": seg1_out,
            "hold_tail_s": 0.0,
            "speed_badge": True,
            "cards": [
                (
                    0.0,
                    seg1_out + 0.1,
                    {
                        "id": "s4_a2_alert",
                        "kicker": "HOLD EXPIRY · 45 S DEMO (DEFAULT 15 MIN)",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s4_a2_alert"],
                    },
                ),
            ],
        },
        {
            "label": "a2_expired",
            "start": seg1_end,
            "end": t_end,
            "target_out": seg2_out,
            "hold_tail_s": max(0.0, seg2_out - seg2_raw),
            "speed_badge": False,
            "cards": [
                (
                    0.0,
                    seg2_out + 0.1,
                    {
                        "id": "s4_a2_expired",
                        "kicker": "SLOT RELEASED · 45 S DEMO (DEFAULT 15 MIN)",
                        "sender": "Signboard -> Owner",
                        "text": msgs["s4_a2_expired"],
                        "dark": True,
                    },
                ),
            ],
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
    msgs = _load_run_messages()

    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    summary: dict = {"messages": msgs}
    if target in ("all", "s3"):
        summary["S3"] = render_s3(scenes["S3"]["scene_duration_s"], corner_png, msgs)
    if target in ("all", "s4"):
        summary["S4"] = render_s4(scenes["S4"]["scene_duration_s"], corner_png, msgs)
    if summary:
        (BUILD_DIR / "v2_live_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
