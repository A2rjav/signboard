"""Synthesise S1-S6 narration with Gemini Kore TTS, trim silences / atempo if >3:00, align captions via silencedetect, and run checks."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

from dotenv import dotenv_values
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard import llm
from video.v2_pronunciation import (
    TranscriptResult,
    align_words,
    ffprobe_duration,
    get_real_readback_counts,
    inspect_audio_health,
    int_to_words,
    split_sentences,
)

BUILD_DIR = ROOT / "video" / "build"
KORE_DIR = BUILD_DIR / "v2_audio_kore"
AUDIO_DIR = BUILD_DIR / "v2_audio"
OUT_DIR = Path(r"D:\Hackathons\Unthought\video")

PRIMARY_MODEL = "gemini-3.8-flash-tts"
FALLBACK_MODEL = "gemini-2.5-flash-preview-tts"
VOICE_NAME = "Kore"
STYLE = (
    "Read this as a calm, friendly narrator with a natural Indian English accent, "
    "at a natural conversational pace, not slow: "
)

SCENE_ORDER = ["S1", "S2", "S3", "S4", "S5", "S6"]
MAX_TOTAL_DURATION_S = 180.0
PRE_ROLL_S = 0.20
TAIL_PAD_S = 0.25
XFADE_S = 0.40
MAX_ATEMPO = 1.08

TRANSCRIBE_PROMPT = (
    "Transcribe exactly the words you hear, in order. "
    "Do not correct, complete or normalise anything. "
    "Write numbers the way they are spoken."
)


def build_kore_scenes_text() -> dict[str, dict[str, str]]:
    """Return display and spoken text for S1-S6 using the kept take's real read-back counts."""
    n_match, m_confirm, _src = get_real_readback_counts()
    n_w = " ".join(int_to_words(n_match))
    m_w = " ".join(int_to_words(m_confirm))
    n_cap = n_w.capitalize()
    m_cap = m_w.capitalize()

    if m_confirm == 1:
        s3_disagree_disp = f"{n_match} match. 1 does not. She gets 1 short question and cannot skip it."
        s3_disagree_spk = f"{n_cap} match. One does not. She gets one short question and cannot skip it."
    elif m_confirm == 0:
        s3_disagree_disp = f"All {n_match} match."
        s3_disagree_spk = f"All {n_w} match."
    else:
        s3_disagree_disp = f"{n_match} match. {m_confirm} do not. She gets {m_confirm} short questions and cannot skip them."
        s3_disagree_spk = f"{n_cap} match. {m_cap} do not. She gets {m_w} short questions and cannot skip them."

    return {
        "S1": {
            "display": (
                "A salon's rate card says a gents haircut costs Rs 300. The owner adds one rule on WhatsApp: "
                "after 6 pm, Rs 50 extra. So what does a haircut cost at exactly 6:00? One reading says Rs 300. "
                "The published price said Rs 350. An AI assistant would have quoted one of them with full "
                "confidence. Signboard asks the owner first."
            ),
            "spoken": (
                "A salon's rate card says a gents haircut costs three hundred rupees. The owner adds one rule on "
                "WhatsApp: after six p.m., fifty rupees extra. So what does a haircut cost at exactly six o'clock? "
                "One reading says three hundred rupees. The published price said three hundred and fifty rupees. "
                "An AI assistant would have quoted one of them with full confidence. Signboard asks the owner first."
            ),
        },
        "S2": {
            "display": (
                "Signboard 2.0 turns one photo of a rate card and the owner's own words into prices and rules "
                "that AI assistants can trust: checked before going live, approved by the owner, and dated."
            ),
            "spoken": (
                "Signboard two point oh turns one photo of a rate card and the owner's own words into prices "
                "and rules that AI assistants can trust: checked before going live, approved by the owner, and dated."
            ),
        },
        "S3": {
            "display": (
                "This is the real flow, in our WhatsApp simulator. The owner types her rules in Hinglish and "
                "sends a photo of the card. A model reads 19 prices and writes her rules as code. Then the "
                "read-back test runs. It picks 10 bookings at the awkward moments: exactly 6 pm, the last slot, "
                "a closed day. One model reads only the photo and her words. The other side is not a model: it "
                f"is the same price that our connector gives a customer. {s3_disagree_disp} "
                "She answers, and only then the shop goes live: 10/10 checked, approved by owner, with today's date."
            ),
            "spoken": (
                "This is the real flow, in our WhatsApp simulator. The owner types her rules in Hinglish and "
                "sends a photo of the card. A model reads nineteen prices and writes her rules as code. Then "
                "the read-back test runs. It picks ten bookings at the awkward moments: exactly six p.m., the "
                "last slot, a closed day. One model reads only the photo and her words. The other side is not a "
                f"model: it is the same price that our connector gives a customer. {s3_disagree_spk} "
                "She answers, and only then the shop goes live: ten out of ten checked, approved by owner, with today's date."
            ),
        },
        "S4": {
            "display": (
                "A customer asks an AI assistant for a gents haircut under Rs 400 near Indiranagar, Saturday at "
                "6 pm. The assistant calls one connector. Three salons compete. One is skipped: its evening "
                "surcharge takes it to Rs 420. The assistant requests a booking. The owner gets a short code, A1, "
                'and replies "A1 yes". Only her number can confirm it. A second request that nobody answers '
                "expires after 45 seconds in this demo. The default is 15 minutes."
            ),
            "spoken": (
                "A customer asks an AI assistant for a gents haircut under four hundred rupees near Indiranagar, "
                "Saturday at six p.m. The assistant calls one connector. Three salons compete. One is skipped: "
                "its evening surcharge takes it to four hundred and twenty rupees. The assistant requests a booking. "
                'The owner gets a short code, A one, and replies "A one, yes". Only her number can confirm it. '
                "A second request that nobody answers expires after forty-five seconds in this demo. The default "
                "is fifteen minutes."
            ),
        },
        "S5": {
            "display": (
                f"This is the full log of that run: 10 checks, {m_confirm} flagged, "
                f"{'both real' if m_confirm == 2 else 'all real'}. It is one synthetic demo card with a "
                "team member as the owner, so it is a demonstration, not an evaluation. The larger evaluation "
                "on 20 real cards has not been run yet."
            ),
            "spoken": (
                f"This is the full log of that run: ten checks, {m_w} flagged, "
                f"{'both real' if m_confirm == 2 else 'all real'}. It is one synthetic demo card with a "
                "team member as the owner, so it is a demonstration, not an evaluation. The larger evaluation "
                "on twenty real cards has not been run yet."
            ),
        },
        "S6": {
            "display": (
                "Signboard 2.0 was built during UNTHOUGHT on our own prototype from 13 December. New in these "
                "48 hours: the read-back test, voice-note rules, the shop search connector, short-code "
                "confirmations, and dated approval everywhere. The repository lists both."
            ),
            "spoken": (
                "Signboard two point oh was built during Unthought on our own prototype from the thirteenth of "
                "December. New in these forty-eight hours: the read-back test, voice-note rules, the shop search "
                "connector, short-code confirmations, and dated approval everywhere. The repository lists both."
            ),
        },
    }


def _is_retryable(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 503, 504):
        return True
    s = str(exc).upper()
    return any(tok in s for tok in ("503", "429", "504", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "TIMEOUT", "DEADLINE"))


def _write_wav_bytes(data: bytes, mime: str, out_wav: Path) -> None:
    if data.startswith(b"RIFF"):
        out_wav.write_bytes(data)
        return
    # Raw PCM (e.g. audio/L16) -> wrap in 24 kHz, 16-bit, mono WAV header
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(data)


def synth_scene_kore(client: genai.Client, sid: str, spoken: str, out_wav: Path) -> str:
    """Synthesise one scene with Gemini Kore TTS. Returns the model name used."""
    backoffs = [3.0, 7.0, 15.0]
    last_err: Exception | None = None
    for model in (PRIMARY_MODEL, FALLBACK_MODEL):
        for attempt in range(1, len(backoffs) + 2):
            try:
                r = client.models.generate_content(
                    model=model,
                    contents=STYLE + spoken,
                    config=types.GenerateContentConfig(
                        response_modalities=["AUDIO"],
                        speech_config=types.SpeechConfig(
                            voice_config=types.VoiceConfig(
                                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE_NAME)
                            )
                        ),
                    ),
                )
                part = r.candidates[0].content.parts[0]
                data, mime = part.inline_data.data, part.inline_data.mime_type or ""
                if not data or len(data) < 2000:
                    raise RuntimeError(f"Empty/short audio payload ({len(data) if data else 0} bytes)")
                _write_wav_bytes(data, mime, out_wav)
                return model
            except Exception as exc:
                last_err = exc
                print(f"[{sid}] {model} attempt {attempt} failed: {exc}", file=sys.stderr)
                if _is_retryable(exc) and attempt <= len(backoffs):
                    time.sleep(backoffs[attempt - 1])
                    continue
                if _is_retryable(exc):
                    break  # move to fallback model
                # Non-retryable error (e.g. model not found) -> try fallback model if on primary
                break
    raise RuntimeError(f"Speech synthesis failed for {sid} on both {PRIMARY_MODEL} and {FALLBACK_MODEL}: {last_err}")


def detect_silences(wav_path: Path, noise_db: str = "-38dB", min_dur: float = 0.18) -> list[dict]:
    """Run ffmpeg silencedetect and return list of {start, end, dur, mid}."""
    res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(wav_path),
            "-af",
            f"silencedetect=noise={noise_db}:d={min_dur}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    events: list[dict] = []
    cur_start: float | None = None
    for line in res.stderr.splitlines():
        m_s = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m_s:
            cur_start = float(m_s.group(1))
            continue
        m_e = re.search(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)", line)
        if m_e:
            end_t = float(m_e.group(1))
            dur_t = float(m_e.group(2))
            start_t = cur_start if cur_start is not None else max(0.0, end_t - dur_t)
            events.append(
                {
                    "start": start_t,
                    "end": end_t,
                    "dur": dur_t,
                    "mid": 0.5 * (start_t + end_t),
                }
            )
            cur_start = None
    return events


def strip_spoken_style_prefix(in_wav: Path, out_wav: Path) -> float:
    """gemini-3.8-flash-tts reads the STYLE prefix aloud before pausing (~0.5-1.2s) around 6-9s.
    Find that pause and trim the audio cleanly right before the narration starts.
    Returns the timestamp (seconds) where the narration begins.
    """
    sils = detect_silences(in_wav, noise_db="-38dB", min_dur=0.18)
    # The pause right after 'not slow.' is always the longest silence in [5.5s, 10.0s]
    candidates = [s for s in sils if 5.5 <= s["start"] <= 10.0]
    if not candidates:
        raise RuntimeError(f"Could not find post-style pause in {in_wav.name}; sils={sils[:8]}")
    pause = max(candidates, key=lambda s: s["dur"])
    cut_t = max(0.0, pause["end"] - 0.04)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(in_wav),
            "-af",
            f"atrim=start={cut_t:.4f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d=0.015",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_wav),
        ],
        check=True,
    )
    return cut_t


def trim_long_silences(in_wav: Path, out_wav: Path, threshold_s: float = 0.60, target_s: float = 0.45) -> list[dict]:
    """Trim inter-sentence silences > threshold_s down to target_s. Returns trimmed spans."""
    dur = ffprobe_duration(in_wav)
    sils = detect_silences(in_wav, noise_db="-42dB", min_dur=threshold_s)
    # Only trim internal silences (not leading or trailing edge silences)
    internal = [s for s in sils if s["start"] > 0.15 and s["end"] < dur - 0.15 and s["dur"] > threshold_s]
    if not internal:
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(in_wav), "-ar", "48000", "-ac", "2", str(out_wav)],
            check=True,
        )
        return []

    keep_parts: list[tuple[float, float]] = []
    cur = 0.0
    half = target_s / 2.0
    trimmed_log: list[dict] = []
    for s in internal:
        # Keep up to s["start"] + half, then resume at s["end"] - half
        cut_start = s["start"] + half
        cut_end = s["end"] - half
        if cut_end <= cut_start + 0.01:
            continue
        keep_parts.append((cur, cut_start))
        cur = cut_end
        trimmed_log.append({"orig_dur": round(s["dur"], 3), "new_dur": target_s, "at": round(s["start"], 3)})
    keep_parts.append((cur, dur))

    if len(keep_parts) <= 1:
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(in_wav), "-ar", "48000", "-ac", "2", str(out_wav)],
            check=True,
        )
        return []

    filters = []
    cat_in = []
    for i, (a, b) in enumerate(keep_parts):
        filters.append(f"[0:a]atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS[p{i}]")
        cat_in.append(f"[p{i}]")
    filters.append(f"{''.join(cat_in)}concat=n={len(keep_parts)}:v=0:a=1[out]")

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(in_wav),
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[out]",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_wav),
        ],
        check=True,
    )
    return trimmed_log


def apply_atempo_and_normalize(in_wav: Path, out_wav: Path, atempo: float = 1.0, target_mean_db: float = -24.0) -> None:
    """Apply optional atempo (<=1.08) and normalize mean volume cleanly with peak headroom."""
    cur_wav = in_wav
    if abs(atempo - 1.0) > 1e-4:
        tmp_t = in_wav.with_name(in_wav.stem + "_tempo.wav")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(in_wav),
                "-filter:a",
                f"atempo={atempo:.5f}",
                "-ar",
                "48000",
                "-ac",
                "2",
                str(tmp_t),
            ],
            check=True,
        )
        cur_wav = tmp_t

    # Measure mean/max volume and scale cleanly without clipping (keep max <= -3.5 dB)
    health = inspect_audio_health(cur_wav)
    gain_db = target_mean_db - health["mean_volume_db"]
    max_allowed_gain = -3.5 - health["max_volume_db"]
    gain_db = min(gain_db, max_allowed_gain)

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(cur_wav),
            "-af",
            f"volume={gain_db:+.2f}dB",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_wav),
        ],
        check=True,
    )


def align_sentences_by_silence(
    display_text: str,
    spoken_text: str,
    wav_path: Path,
) -> tuple[list[dict], list[dict]]:
    """Detect sentence gaps with ffmpeg silencedetect and align them to sentence boundaries."""
    dur = ffprobe_duration(wav_path)
    disp_sents = split_sentences(display_text)
    spk_sents = split_sentences(spoken_text)
    n = len(disp_sents)
    if n <= 1:
        return [{"text": disp_sents[0], "start_s": 0.0, "end_s": round(dur, 3)}], []

    # Try progressively finer silence thresholds until we have enough internal gaps
    sils: list[dict] = []
    for noise_db, min_d in [("-38dB", 0.22), ("-36dB", 0.16), ("-34dB", 0.12), ("-32dB", 0.08)]:
        raw_sils = detect_silences(wav_path, noise_db=noise_db, min_dur=min_d)
        cand = [s for s in raw_sils if 0.25 < s["mid"] < (dur - 0.25)]
        if len(cand) >= n - 1:
            sils = cand
            break
        if len(cand) > len(sils):
            sils = cand

    # Estimate speech start/end (excluding leading/trailing silence if any)
    all_sils = detect_silences(wav_path, noise_db="-42dB", min_dur=0.10)
    speech_start = all_sils[0]["end"] if (all_sils and all_sils[0]["start"] < 0.08) else 0.0
    speech_end = all_sils[-1]["start"] if (all_sils and all_sils[-1]["end"] > dur - 0.08) else dur
    speech_span = max(0.5, speech_end - speech_start)

    # Word counts per spoken sentence (falling back to display if counts differ)
    ref_sents = spk_sents if len(spk_sents) == n else disp_sents
    w_counts = [max(1, len(s.split())) for s in ref_sents]
    total_words = sum(w_counts)
    expected_bounds: list[float] = []
    cum = 0
    for k in range(n - 1):
        cum += w_counts[k]
        expected_bounds.append(speech_start + speech_span * (cum / total_words))

    boundaries: list[float] = []
    if len(sils) >= n - 1:
        # DP to match n-1 expected boundaries to strictly increasing silences in sils
        m = len(sils)
        k_cnt = n - 1
        INF = 1e12
        dp = [[INF] * m for _ in range(k_cnt)]
        prev = [[-1] * m for _ in range(k_cnt)]
        for j in range(m):
            # Prefer close to expected time and longer pause duration
            dp[0][j] = abs(sils[j]["mid"] - expected_bounds[0]) - 0.35 * min(1.0, sils[j]["dur"])
        for i in range(1, k_cnt):
            for j in range(i, m):
                cost_ij = abs(sils[j]["mid"] - expected_bounds[i]) - 0.35 * min(1.0, sils[j]["dur"])
                best_v = INF
                best_p = -1
                for pj in range(i - 1, j):
                    # Also discourage implausibly tiny sentence durations (<0.4s)
                    if sils[j]["mid"] - sils[pj]["mid"] < 0.45:
                        continue
                    v = dp[i - 1][pj] + cost_ij
                    if v < best_v:
                        best_v = v
                        best_p = pj
                if best_p == -1:
                    # Fallback without minimum gap check
                    for pj in range(i - 1, j):
                        v = dp[i - 1][pj] + cost_ij
                        if v < best_v:
                            best_v = v
                            best_p = pj
                dp[i][j] = best_v
                prev[i][j] = best_p
        last_j = min(range(k_cnt - 1, m), key=lambda j: dp[k_cnt - 1][j])
        chosen_idx = [0] * k_cnt
        cur_j = last_j
        for i in range(k_cnt - 1, -1, -1):
            chosen_idx[i] = cur_j
            cur_j = prev[i][cur_j]
        boundaries = [round(sils[j]["mid"], 3) for j in chosen_idx]
    else:
        # Greedily snap available silences to nearest expected boundary, fill rest proportionally
        assigned: dict[int, float] = {}
        used_sil: set[int] = set()
        for b_idx, exp_t in enumerate(expected_bounds):
            best_j = None
            best_dist = 1.6  # max snap distance
            for j, s in enumerate(sils):
                if j in used_sil:
                    continue
                d = abs(s["mid"] - exp_t)
                if d < best_dist:
                    best_dist = d
                    best_j = j
            if best_j is not None:
                assigned[b_idx] = sils[best_j]["mid"]
                used_sil.add(best_j)
        # Ensure monotonicity & fill missing bounds by word count between anchors
        anchors: list[tuple[int, float]] = [(-1, 0.0)]
        last_t = 0.0
        for b_idx in range(n - 1):
            if b_idx in assigned and assigned[b_idx] > last_t + 0.35:
                anchors.append((b_idx, assigned[b_idx]))
                last_t = assigned[b_idx]
        anchors.append((n - 1, dur))

        boundaries = [0.0] * (n - 1)
        for a_i in range(len(anchors) - 1):
            idx_a, t_a = anchors[a_i]
            idx_b, t_b = anchors[a_i + 1]
            span_words = sum(w_counts[idx_a + 1 : idx_b + 1])
            acc_w = 0
            for k in range(idx_a + 1, idx_b):
                acc_w += w_counts[k]
                boundaries[k] = round(t_a + (t_b - t_a) * (acc_w / max(1, span_words)), 3)
            if idx_b < n - 1:
                boundaries[idx_b] = round(t_b, 3)

    spans: list[dict] = []
    starts = [0.0] + boundaries
    ends = boundaries + [round(dur, 3)]
    for sent, st, en in zip(disp_sents, starts, ends):
        spans.append({"text": sent, "start_s": round(st, 3), "end_s": round(en, 3)})
    return spans, sils


def transcribe_wav_with_fallback(wav_path: Path) -> tuple[str | None, str | None, str | None]:
    """Transcribe wav using repo's llm.json_call_media (with fallback model).
    Returns (transcript, model_note, error_reason).
    """
    raw = wav_path.read_bytes()
    # First try fast=False (tries primary gemini-3.5-flash then fast fallback gemini-3.5-flash-lite),
    # then try fast=True explicitly if needed.
    last_err: Exception | None = None
    for fast_flag in (True, False):
        try:
            res = llm.json_call_media(
                TRANSCRIBE_PROMPT,
                TranscriptResult,
                media_bytes=raw,
                mime_type="audio/wav",
                fast=fast_flag,
            )
            used = "gemini-3.5-flash-lite" if fast_flag else "gemini-3.5-flash / gemini-3.5-flash-lite fallback"
            return res.transcript.strip(), used, None
        except Exception as exc:
            last_err = exc
            time.sleep(2.0)
    return None, None, str(last_err)


def main() -> None:
    skip_synth = "--skip-synth" in sys.argv
    KORE_DIR.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    scenes_cfg = build_kore_scenes_text()
    env = dotenv_values(ROOT / ".env")
    api_key = env.get("GEMINI_API_KEY", "")
    if not api_key and not skip_synth:
        raise RuntimeError("GEMINI_API_KEY missing from .env")
    client = genai.Client(api_key=api_key) if not skip_synth else None

    raw_models: dict[str, str] = {}
    raw_durs: dict[str, float] = {}
    nostyle_wavs: dict[str, Path] = {}
    nostyle_durs: dict[str, float] = {}
    prefix_cuts: dict[str, float] = {}

    for sid in SCENE_ORDER:
        raw_wav = KORE_DIR / f"{sid}_raw.wav"
        nostyle_wav = KORE_DIR / f"{sid}_nostyle.wav"
        if not skip_synth:
            assert client is not None
            used_model = synth_scene_kore(client, sid, scenes_cfg[sid]["spoken"], raw_wav)
            raw_models[sid] = used_model
        else:
            raw_models[sid] = PRIMARY_MODEL
        raw_durs[sid] = ffprobe_duration(raw_wav)
        cut_t = strip_spoken_style_prefix(raw_wav, nostyle_wav)
        prefix_cuts[sid] = round(cut_t, 3)
        nostyle_wavs[sid] = nostyle_wav
        nostyle_durs[sid] = ffprobe_duration(nostyle_wav)
        print(
            f"[RAW {sid}] model={raw_models[sid]} raw={raw_durs[sid]:.3f}s "
            f"(style prefix cut@{cut_t:.3f}s -> {nostyle_durs[sid]:.3f}s)"
        )

    def est_total(durs: dict[str, float]) -> float:
        return sum(PRE_ROLL_S + d + TAIL_PAD_S for d in durs.values()) - XFADE_S * (len(SCENE_ORDER) - 1)

    raw_total = est_total(nostyle_durs)
    print(f"\nNarration estimated video total (after style-prefix strip): {raw_total:.2f}s (limit: {MAX_TOTAL_DURATION_S:.2f}s)")

    # Step 1 of timing budget: trim inter-sentence silences > 0.6s down to 0.45s if > 180s
    trimmed_info: dict[str, list[dict]] = {}
    step1_wavs: dict[str, Path] = {}
    step1_durs: dict[str, float] = {}
    need_trim = raw_total > MAX_TOTAL_DURATION_S

    for sid in SCENE_ORDER:
        trim_wav = KORE_DIR / f"{sid}_trimmed.wav"
        if need_trim:
            t_log = trim_long_silences(nostyle_wavs[sid], trim_wav, threshold_s=0.60, target_s=0.45)
        else:
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(nostyle_wavs[sid]), "-ar", "48000", "-ac", "2", str(trim_wav)],
                check=True,
            )
            t_log = []
        trimmed_info[sid] = t_log
        step1_wavs[sid] = trim_wav
        step1_durs[sid] = ffprobe_duration(trim_wav)
        print(f"[TRIM {sid}] {nostyle_durs[sid]:.3f}s -> {step1_durs[sid]:.3f}s (trimmed {len(t_log)} silences)")

    trimmed_total = est_total(step1_durs)
    print(f"After silence trimming estimated total: {trimmed_total:.2f}s")

    # Step 2 of timing budget: if still > 180s, apply atempo up to 1.08
    atempo = 1.0
    if trimmed_total > MAX_TOTAL_DURATION_S:
        # Target slightly under 180.0s (e.g. 178.5s) to leave safe margin for encoding rounding
        sum_audio_cur = sum(step1_durs.values())
        overhead = len(SCENE_ORDER) * (PRE_ROLL_S + TAIL_PAD_S) - (len(SCENE_ORDER) - 1) * XFADE_S
        target_audio_sum = (MAX_TOTAL_DURATION_S - 0.8) - overhead
        needed_atempo = sum_audio_cur / target_audio_sum
        atempo = min(MAX_ATEMPO, round(needed_atempo, 4))
        print(f"Applying atempo={atempo:.4f} (needed {needed_atempo:.4f}, cap {MAX_ATEMPO})")

    scene_results: dict[str, dict] = {}
    listen_manually: list[str] = []
    transcribe_models_used: set[str] = set()
    transcribe_failures: list[str] = []

    for sid in SCENE_ORDER:
        final_wav = AUDIO_DIR / f"{sid}.wav"
        apply_atempo_and_normalize(step1_wavs[sid], final_wav, atempo=atempo, target_mean_db=-24.0)
        dur = ffprobe_duration(final_wav)
        health = inspect_audio_health(final_wav)
        sents, sils = align_sentences_by_silence(
            scenes_cfg[sid]["display"],
            scenes_cfg[sid]["spoken"],
            final_wav,
        )

        transcript, tr_model, tr_err = transcribe_wav_with_fallback(final_wav)
        if transcript is not None:
            if tr_model:
                transcribe_models_used.add(tr_model)
            align = align_words(scenes_cfg[sid]["spoken"], transcript)
            match_rate = align["match_rate"]
            mismatches = align["mismatches"]
            for mm in mismatches:
                if mm["expected"]:
                    listen_manually.append(f"{sid}: expected '{mm['expected']}', heard '{mm['got']}'")
        else:
            match_rate = None
            mismatches = []
            transcribe_failures.append(f"{sid}: {tr_err}")

        scene_results[sid] = {
            "display": scenes_cfg[sid]["display"],
            "spoken": scenes_cfg[sid]["spoken"],
            "tts_model": raw_models[sid],
            "raw_duration_s": round(raw_durs[sid], 3),
            "prefix_cut_s": prefix_cuts[sid],
            "nostyle_duration_s": round(nostyle_durs[sid], 3),
            "trimmed_silences": trimmed_info[sid],
            "trimmed_duration_s": round(step1_durs[sid], 3),
            "atempo": atempo,
            "transcript": transcript,
            "transcribe_error": tr_err,
            "match_rate": match_rate,
            "mismatches": mismatches,
            "wav": str(final_wav),
            "audio_duration_s": round(dur, 3),
            "scene_duration_s": round(PRE_ROLL_S + dur + TAIL_PAD_S, 3),
            "health": health,
            "detected_silences": sils,
            "sentences": sents,
        }
        mr_str = f"{match_rate:.1%}" if match_rate is not None else "N/A"
        print(
            f"[FINAL {sid}] dur={dur:.2f}s (scene {scene_results[sid]['scene_duration_s']:.2f}s) "
            f"mean={health['mean_volume_db']}dB max={health['max_volume_db']}dB "
            f"sents={len(sents)} sils={len(sils)} match={mr_str}"
        )

    final_est_total = sum(s["scene_duration_s"] for s in scene_results.values()) - XFADE_S * (len(SCENE_ORDER) - 1)
    meta = {
        "voice": f"Gemini {VOICE_NAME} ({', '.join(sorted(set(raw_models.values())))})",
        "style_prefix": STYLE,
        "atempo": atempo,
        "silence_trimmed": need_trim,
        "raw_estimated_total_s": round(raw_total, 2),
        "trimmed_estimated_total_s": round(trimmed_total, 2),
        "estimated_total_s": round(final_est_total, 2),
        "scenes": scene_results,
    }
    (AUDIO_DIR / "narration_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"\nSaved narration_meta.json -> est total={final_est_total:.2f}s")

    # Preserve existing check sheet section in pronunciation_report.md
    report_path = OUT_DIR / "pronunciation_report.md"
    existing_check_section = ""
    if report_path.is_file():
        old_rep = report_path.read_text(encoding="utf-8")
        marker = "## Check Sheet (`pronunciation_check.mp3`)"
        if marker in old_rep:
            existing_check_section = old_rep[old_rep.index(marker) :].rstrip()

    tr_model_label = (
        ", ".join(sorted(transcribe_models_used))
        if transcribe_models_used
        else "not checked (no transcription model answered)"
    )
    lines: list[str] = [
        "# Pronunciation & Audio Health Report (Signboard 2.0 — Gemini Kore)",
        "",
        f"- **Voice**: Gemini `{VOICE_NAME}` (`{', '.join(sorted(set(raw_models.values())))}`)",
        f"- **Style prefix**: `{STYLE}`",
        f"- **Post-processing**: silence_trimmed={need_trim}, atempo={atempo}",
        f"- **Transcription check model**: {tr_model_label}",
        "",
        "## Scene Narration Checks (S1–S6)",
        "",
    ]
    for sid in SCENE_ORDER:
        info = scene_results[sid]
        h = info["health"]
        mr_txt = f"{info['match_rate']:.1%}" if info["match_rate"] is not None else "not checked"
        lines.extend(
            [
                f"### {sid} ({info['audio_duration_s']:.2f}s, match rate: {mr_txt})",
                f"- **Spoken (final)**: {info['spoken']}",
                (
                    f"- **Transcript**: {info['transcript']}"
                    if info["transcript"] is not None
                    else f"- **Transcript**: not checked: {info['transcribe_error']}"
                ),
                f"- **Audio health**: mean={h['mean_volume_db']} dB, max={h['max_volume_db']} dB, clipping_risk={h['clipping_risk']}, silences_gt_0.6s={h['long_silences_s']}",
            ]
        )
        if info["mismatches"]:
            lines.append(
                "- **Remaining differences**: "
                + "; ".join(f"`{m['expected']}` -> `{m['got']}`" for m in info["mismatches"])
            )
        lines.append("")

    lines.append("## Listen to these yourself")
    lines.append("")
    if transcribe_failures and not listen_manually:
        lines.append(f"- Transcription not available ({'; '.join(transcribe_failures)}); listen to all scenes manually.")
    elif listen_manually:
        for item in listen_manually:
            lines.append(f"- {item}")
    else:
        lines.append("- None — all words matched the machine transcript.")
    lines.append("")

    if existing_check_section:
        lines.append(existing_check_section)
        lines.append("")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {report_path}")


if __name__ == "__main__":
    main()
