"""Assemble S1-S6 clips + narration + quiet ambient pad + burned-in display subtitles + loudnorm + previews."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
AUDIO_META = BUILD_DIR / "v2_audio" / "narration_meta.json"
CLIPS_DIR = BUILD_DIR / "v2_clips"
ASSEMBLE_DIR = BUILD_DIR / "v2_assemble"
OUT_DIR = Path(r"D:\Hackathons\Unthought\video")

OUT_MP4 = OUT_DIR / "signboard2_demo.mp4"
OUT_SRT = OUT_DIR / "signboard2_demo.srt"

SCENE_ORDER = ["S1", "S2", "S3", "S4", "S5", "S6"]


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


def fmt_srt_time(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    h = ms_total // 3_600_000
    m = (ms_total % 3_600_000) // 60_000
    s = (ms_total % 60_000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_ass_time(sec: float) -> str:
    cs_total = max(0, int(round(sec * 100)))
    h = cs_total // 360_000
    m = (cs_total % 360_000) // 6000
    s = (cs_total % 6000) // 100
    cs = cs_total % 100
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def split_to_max_2_lines(text: str, width: int = 44) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= width:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)

    chunks: list[str] = []
    for i in range(0, len(lines), 2):
        chunks.append("\n".join(lines[i : i + 2]))
    return chunks


def build_subtitles(
    meta: dict, clip_durations: dict[str, float], xfade_d: float = 0.4
) -> tuple[list[dict], Path, Path, dict[str, tuple[float, float]]]:
    cues: list[dict] = []
    scene_windows: dict[str, tuple[float, float]] = {}
    scene_start = 0.0
    for sid in SCENE_ORDER:
        s_meta = meta["scenes"][sid]
        clip_d = clip_durations[sid]
        scene_windows[sid] = (scene_start, scene_start + clip_d)
        for sent in s_meta["sentences"]:
            st = scene_start + 0.2 + float(sent["start_s"])
            en = scene_start + 0.2 + float(sent["end_s"])
            text = sent["text"].strip()
            chunks = split_to_max_2_lines(text, width=64)
            if len(chunks) == 1:
                cues.append({"start": st, "end": en, "text": chunks[0]})
            else:
                total_chars = sum(max(1, len(ch.replace("\n", " "))) for ch in chunks)
                cur_t = st
                dur = en - st
                for ci, ch in enumerate(chunks):
                    frac = max(1, len(ch.replace("\n", " "))) / total_chars
                    next_t = en if ci == len(chunks) - 1 else cur_t + dur * frac
                    cues.append({"start": cur_t, "end": next_t, "text": ch})
                    cur_t = next_t
        scene_start += clip_d - xfade_d

    for i in range(len(cues) - 1):
        if cues[i]["end"] > cues[i + 1]["start"]:
            cues[i]["end"] = max(cues[i]["start"] + 0.2, cues[i + 1]["start"] - 0.02)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    srt_lines: list[str] = []
    for idx, c in enumerate(cues, 1):
        srt_lines.append(f"{idx}\n{fmt_srt_time(c['start'])} --> {fmt_srt_time(c['end'])}\n{c['text']}\n")
    OUT_SRT.write_text("\n".join(srt_lines), encoding="utf-8")

    ASSEMBLE_DIR.mkdir(parents=True, exist_ok=True)
    ass_path = ASSEMBLE_DIR / "subtitles.ass"
    ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Segoe UI,36,&H00FCEFE3,&H00FCEFE3,&H0022150F,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,80,80,18,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ass_events = []
    for c in cues:
        txt_ass = c["text"].replace("\n", "\\N")
        ass_events.append(f"Dialogue: 0,{fmt_ass_time(c['start'])},{fmt_ass_time(c['end'])},Default,,0,0,0,,{txt_ass}")
    ass_path.write_text(ass_header + "\n".join(ass_events) + "\n", encoding="utf-8")
    return cues, OUT_SRT, ass_path, scene_windows


def extract_previews(mp4_path: Path, scene_windows: dict[str, tuple[float, float]]) -> None:
    for sid in SCENE_ORDER:
        st, en = scene_windows[sid]
        mid = (st + en) / 2.0
        out_png = OUT_DIR / f"preview_{sid}.png"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{mid:.3f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                str(out_png),
            ],
            check=True,
        )
        print(f"Extracted {out_png.name} at t={mid:.2f}s")


def main() -> None:
    ASSEMBLE_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    meta = json.loads(AUDIO_META.read_text(encoding="utf-8"))

    clip_durations: dict[str, float] = {}
    muxed_paths: list[Path] = []

    for sid in SCENE_ORDER:
        v_path = CLIPS_DIR / f"{sid}.mp4"
        a_path = Path(meta["scenes"][sid]["wav"])
        if not v_path.is_file():
            raise FileNotFoundError(f"Missing scene clip: {v_path}")
        dur = ffprobe_duration(v_path)
        clip_durations[sid] = dur

        muxed = ASSEMBLE_DIR / f"{sid}_mux.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(v_path),
                "-i",
                str(a_path),
                "-filter_complex",
                f"[0:v]fps=30,scale=1920:1080:flags=lanczos,format=yuv420p,setsar=1[v];"
                f"[1:a]adelay=200|200,apad,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[a]",
                "-map",
                "[v]",
                "-map",
                "[a]",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "16",
                "-c:a",
                "pcm_s16le",
                "-ar",
                "48000",
                str(muxed),
            ],
            check=True,
        )
        muxed_paths.append(muxed)
        print(f"Muxed {sid}: {dur:.3f}s")

    xf = 0.4
    inputs = []
    for p in muxed_paths:
        inputs.extend(["-i", str(p)])

    v_filters = []
    a_filters = []
    cur_v = "[0:v]"
    cur_a = "[0:a]"
    cum_d = clip_durations[SCENE_ORDER[0]]
    for i in range(1, len(SCENE_ORDER)):
        sid = SCENE_ORDER[i]
        offset = cum_d - xf
        out_v = f"[v{i}]" if i < len(SCENE_ORDER) - 1 else "[vcat]"
        out_a = f"[a{i}]" if i < len(SCENE_ORDER) - 1 else "[acat]"
        v_filters.append(f"{cur_v}[{i}:v]xfade=transition=fade:duration={xf}:offset={offset:.3f}{out_v}")
        a_filters.append(f"{cur_a}[{i}:a]acrossfade=d={xf}:c1=qsin:c2=qsin{out_a}")
        cur_v = out_v
        cur_a = out_a
        cum_d = offset + clip_durations[sid]

    joined_mp4 = ASSEMBLE_DIR / "joined_no_subs.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(v_filters + a_filters),
            "-map",
            "[vcat]",
            "-map",
            "[acat]",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "30",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            str(joined_mp4),
        ],
        check=True,
    )
    joined_dur = ffprobe_duration(joined_mp4)
    print(f"Joined xfade video: {joined_dur:.3f}s")

    cues, srt_path, ass_path, scene_windows = build_subtitles(meta, clip_durations, xfade_d=xf)
    print(f"Wrote {len(cues)} subtitle cues -> {srt_path}")

    # Subtle warm ambient pad (-33 dB)
    pad_wav = ASSEMBLE_DIR / "ambient_pad.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=130.81:sample_rate=48000:duration={joined_dur:.3f}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=196.00:sample_rate=48000:duration={joined_dur:.3f}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=293.66:sample_rate=48000:duration={joined_dur:.3f}",
            "-filter_complex",
            f"[0:a][1:a][2:a]amix=inputs=3:weights=1 0.7 0.45,lowpass=f=360,volume=-33dB,"
            f"afade=t=in:st=0:d=1.2,afade=t=out:st={max(0.1, joined_dur - 1.8):.3f}:d=1.8,pan=stereo|c0=c0|c1=c0[pad]",
            "-map",
            "[pad]",
            "-c:a",
            "pcm_s16le",
            str(pad_wav),
        ],
        check=True,
    )

    mixed_wav = ASSEMBLE_DIR / "mixed_audio.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(joined_mp4),
            "-i",
            str(pad_wav),
            "-filter_complex",
            "[0:a][1:a]amix=inputs=2:duration=first:normalize=0[aout]",
            "-map",
            "[aout]",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            str(mixed_wav),
        ],
        check=True,
    )

    pass1 = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(mixed_wav),
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    m_json = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", pass1.stderr, re.S)
    if not m_json:
        raise RuntimeError(f"Could not parse loudnorm pass1 stats:\n{pass1.stderr}")
    ln = json.loads(m_json.group(0))
    ln_filter = (
        f"loudnorm=I=-16:TP=-1.5:LRA=11:"
        f"measured_I={ln['input_i']}:measured_TP={ln['input_tp']}:"
        f"measured_LRA={ln['input_lra']}:measured_thresh={ln['input_thresh']}:"
        f"offset={ln['target_offset']}:linear=true"
    )

    ass_escaped = ass_path.as_posix().replace(":", "\\:")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(joined_mp4),
            "-i",
            str(mixed_wav),
            "-vf",
            f"drawbox=x=0:y=ih-110:w=iw:h=110:color=#22150F@1.0:t=fill,"
            f"drawbox=x=0:y=ih-110:w=iw:h=2:color=#F5A511@0.9:t=fill,"
            f"ass='{ass_escaped}',format=yuv420p",
            "-af",
            ln_filter,
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-level",
            "4.1",
            "-preset",
            "medium",
            "-crf",
            "19",
            "-r",
            "30",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            str(OUT_MP4),
        ],
        check=True,
    )

    extract_previews(OUT_MP4, scene_windows)
    size_mb = OUT_MP4.stat().st_size / (1024 * 1024)
    final_d = ffprobe_duration(OUT_MP4)
    print(f"\nDONE! {OUT_MP4} -> {final_d:.2f}s, {size_mb:.2f} MB")


if __name__ == "__main__":
    main()
