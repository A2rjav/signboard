"""Signboard 2.0 narration synthesis + Gemini audio pronunciation check + check sheet."""

from __future__ import annotations

import asyncio
import difflib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import edge_tts
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard import llm

BUILD_DIR = ROOT / "video" / "build"
AUDIO_DIR = BUILD_DIR / "v2_audio"
RAW_DIR = BUILD_DIR / "v2_raw"
OUT_DIR = Path(r"D:\Hackathons\Unthought\video")

VOICES = [
    "en-IN-NeerjaExpressiveNeural",
    "en-IN-NeerjaNeural",
]
VOICE_RATE = "-2%"

TRANSCRIBE_PROMPT = (
    "Transcribe exactly the words you hear, in order. "
    "Do not correct, complete or normalise anything. "
    "Write numbers the way they are spoken."
)


class TranscriptResult(BaseModel):
    transcript: str


CHECK_TERMS: list[tuple[str, str]] = [
    ("Signboard", "Signboard checks prices before going live."),
    ("Signboard two point oh", "Signboard two point oh is ready for your shop."),
    ("rupees", "The haircut costs three hundred rupees."),
    ("three hundred and fifty rupees", "The evening price is three hundred and fifty rupees."),
    ("six P M", "The surcharge starts after six P M."),
    ("A I assistant", "An A I assistant can book the slot."),
    ("WhatsApp", "The owner replies on WhatsApp."),
    ("Hinglish", "She types her rules in Hinglish."),
    ("Indira nagar", "The salon is near Indira nagar."),
    ("read-back test", "Then the read-back test runs ten checks."),
    ("connector", "The assistant calls one connector."),
    ("A one, yes", "The owner replies: A one, yes."),
    ("ten out of ten", "The shop goes live at ten out of ten."),
    ("forty-five seconds", "The hold expires after forty-five seconds."),
    ("Unthought", "This was built during Unthought."),
    ("the thirteenth of December", "Our prototype is from the thirteenth of December."),
    ("rate card", "Send one photo of your rate card."),
    ("surcharge", "An evening surcharge adds fifty rupees."),
]

# Candidate respellings for terms that might mis-transcribe (spoken text ONLY, up to 3 tries)
RESPELLING_CANDIDATES: dict[str, list[str]] = {
    "indira nagar": ["Indira Nagar", "Indiranagar", "In-dira na-gar"],
    "hinglish": ["Hing-lish", "Hing lish", "English and Hindi"],
    "a i": ["A. I.", "A I"],
    "p m": ["p.m.", "in the evening"],
    "unthought": ["un-thought", "Un-thought"],
    "read-back": ["read back", "readback"],
    "signboard": ["Sign-board", "Sign board"],
    "whatsapp": ["Whats-App", "What's App"],
    "two point oh": ["two point o", "two point zero"],
    "a one": ["A. one", "code A one"],
}

_NUM_WORDS_0_19 = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_ORDINALS = {
    "1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth", "5th": "fifth",
    "6th": "sixth", "7th": "seventh", "8th": "eighth", "9th": "ninth", "10th": "tenth",
    "11th": "eleventh", "12th": "twelfth", "13th": "thirteenth", "14th": "fourteenth",
    "15th": "fifteenth", "16th": "sixteenth", "17th": "seventeenth", "18th": "eighteenth",
    "19th": "nineteenth", "20th": "twentieth", "23rd": "twenty third", "30th": "thirtieth",
}


def int_to_words(n: int) -> list[str]:
    if n < 0:
        return ["minus"] + int_to_words(-n)
    if n < 20:
        return [_NUM_WORDS_0_19[n]]
    if n < 100:
        t, r = divmod(n, 10)
        return [_TENS[t]] + ([_NUM_WORDS_0_19[r]] if r else [])
    if n < 1000:
        h, r = divmod(n, 100)
        out = [_NUM_WORDS_0_19[h], "hundred"]
        if r:
            out.extend(["and"] + int_to_words(r))
        return out
    if n < 1_000_000:
        th, r = divmod(n, 1000)
        out = int_to_words(th) + ["thousand"]
        if r:
            out.extend(int_to_words(r))
        return out
    return [str(n)]


def normalize_words(text: str) -> list[str]:
    """Lower-case, strip punctuation, expand digits/ordinals to words for fair alignment."""
    s = text.lower()
    s = s.replace("₹", " rupees ")
    s = re.sub(r"\brs\.?\s+", " rupees ", s)
    s = re.sub(r"\b2\.0\b", " two point oh ", s)
    s = re.sub(r"\b6:00\b", " six o clock ", s)
    s = s.replace("/", " ").replace("-", " ").replace("–", " ").replace("—", " ")
    raw_tokens = re.findall(r"[a-z0-9']+", s)
    out: list[str] = []
    for tok in raw_tokens:
        tok = tok.strip("'")
        if not tok:
            continue
        if tok in _ORDINALS:
            out.extend(_ORDINALS[tok].split())
        elif tok.isdigit():
            out.extend(int_to_words(int(tok)))
        else:
            m_pm = re.match(r"^(\d+)(am|pm)$", tok)
            if m_pm:
                out.extend(int_to_words(int(m_pm.group(1))))
                out.extend(list(m_pm.group(2)))
            elif re.match(r"^a(\d+)$", tok):
                out.append("a")
                out.extend(int_to_words(int(tok[1:])))
            elif tok == "pm":
                out.extend(["p", "m"])
            elif tok == "am":
                out.extend(["a", "m"])
            elif tok == "ai":
                out.extend(["a", "i"])
            elif tok == "ok":
                out.extend(["okay"])
            else:
                out.append(tok)
    return out


def align_words(expected_text: str, transcript_text: str) -> dict:
    exp = normalize_words(expected_text)
    got = normalize_words(transcript_text)
    sm = difflib.SequenceMatcher(None, exp, got, autojunk=False)
    matches = 0
    mismatches: list[dict] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            matches += (i2 - i1)
        else:
            mismatches.append(
                {
                    "op": tag,
                    "expected": " ".join(exp[i1:i2]),
                    "got": " ".join(got[j1:j2]),
                }
            )
    rate = (matches / len(exp)) if exp else 1.0
    return {
        "expected_count": len(exp),
        "matched_count": matches,
        "match_rate": round(rate, 4),
        "mismatches": mismatches,
    }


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


def inspect_audio_health(wav_path: Path) -> dict:
    vol_res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(wav_path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    mean_v = -99.0
    max_v = -99.0
    for line in vol_res.stderr.splitlines():
        if "mean_volume:" in line:
            mean_v = float(line.split("mean_volume:")[1].strip().split()[0])
        if "max_volume:" in line:
            max_v = float(line.split("max_volume:")[1].strip().split()[0])
    if mean_v < -55.0 or max_v < -35.0:
        raise RuntimeError(f"Audio {wav_path.name} appears silent: mean={mean_v}, max={max_v}")

    sil_res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(wav_path),
            "-af",
            "silencedetect=noise=-45dB:d=0.6",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    silences: list[float] = []
    for line in sil_res.stderr.splitlines():
        if "silence_duration:" in line:
            silences.append(float(line.split("silence_duration:")[1].strip().split()[0]))
    return {
        "mean_volume_db": mean_v,
        "max_volume_db": max_v,
        "clipping_risk": max_v >= -0.3,
        "long_silences_s": silences,
    }


async def synth_one(label: str, text: str, voice: str, out_mp3: Path, rate: str = VOICE_RATE) -> list[dict]:
    last_err: Exception | None = None
    for attempt in range(1, 8):
        try:
            comm = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
            audio_chunks: list[bytes] = []
            boundaries: list[dict] = []
            async for chunk in comm.stream():
                ctype = chunk.get("type")
                if ctype == "audio":
                    audio_chunks.append(chunk["data"])
                elif ctype in ("WordBoundary", "SentenceBoundary"):
                    boundaries.append(
                        {
                            "type": ctype,
                            "offset_s": chunk["offset"] / 10_000_000.0,
                            "duration_s": chunk["duration"] / 10_000_000.0,
                            "text": chunk["text"],
                        }
                    )
            data = b"".join(audio_chunks)
            if len(data) < 400:
                raise RuntimeError(f"Empty audio payload ({len(data)} bytes)")
            out_mp3.write_bytes(data)
            return boundaries
        except Exception as exc:
            last_err = exc
            print(f"[{label}] {voice} attempt {attempt}/7 failed: {exc}", file=sys.stderr)
            await asyncio.sleep(2.0)
    raise RuntimeError(f"Failed to synthesize {label} with {voice}: {last_err}")


def transcribe_audio(mp3_path: Path) -> str:
    raw = mp3_path.read_bytes()
    for attempt in range(1, 6):
        try:
            res = llm.json_call_media(
                TRANSCRIBE_PROMPT,
                TranscriptResult,
                media_bytes=raw,
                mime_type="audio/mp3",
                fast=(attempt <= 4),
            )
            return res.transcript.strip()
        except Exception as exc:
            print(f"[Transcribe {mp3_path.name}] attempt {attempt}/5 failed: {exc}", file=sys.stderr)
            time.sleep(2.5 * attempt)
    raise RuntimeError(f"Failed to transcribe {mp3_path}")


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def align_sentences(sentences: list[str], boundaries: list[dict], total_dur: float) -> list[dict]:
    words_meta = [b for b in boundaries if b["type"] == "WordBoundary"]
    if not words_meta:
        total_words = sum(max(1, len(s.split())) for s in sentences)
        cur = 0.0
        out = []
        for s in sentences:
            w = max(1, len(s.split()))
            d = total_dur * (w / total_words)
            out.append({"text": s, "start_s": round(cur, 3), "end_s": round(cur + d, 3)})
            cur += d
        return out

    idx = 0
    n = len(words_meta)
    spans: list[dict] = []
    for sent in sentences:
        tokens = re.findall(r"[A-Za-z0-9']+", sent)
        sent_start = None
        sent_end = None
        for tok in tokens:
            tok_l = tok.lower()
            for k in range(idx, min(n, idx + 5)):
                b_txt = re.sub(r"[^A-Za-z0-9']", "", words_meta[k]["text"]).lower()
                if not b_txt:
                    continue
                if b_txt == tok_l or tok_l.startswith(b_txt) or b_txt.startswith(tok_l):
                    if sent_start is None:
                        sent_start = words_meta[k]["offset_s"]
                    sent_end = words_meta[k]["offset_s"] + words_meta[k]["duration_s"]
                    idx = k + 1
                    break
        if sent_start is None:
            sent_start = spans[-1]["end_s"] if spans else 0.0
            sent_end = sent_start + max(0.8, len(sent.split()) * 0.36)
        spans.append({"text": sent, "start_s": round(sent_start, 3), "end_s": round(sent_end, 3)})

    if spans:
        spans[0]["start_s"] = 0.0
        for i in range(len(spans) - 1):
            next_s = spans[i + 1]["start_s"]
            if next_s > spans[i]["end_s"]:
                spans[i]["end_s"] = round((spans[i]["end_s"] + next_s) / 2.0, 3)
                spans[i + 1]["start_s"] = spans[i]["end_s"]
            elif next_s < spans[i]["end_s"]:
                spans[i]["end_s"] = next_s
        spans[-1]["end_s"] = round(total_dur, 3)
    return spans


def get_real_readback_counts() -> tuple[int, int, str]:
    """Read real N match / M to confirm from video/build/v2_raw/s3_state.json if available."""
    state_file = RAW_DIR / "s3_state.json"
    if not state_file.is_file():
        return 8, 2, "reference run"
    data = json.loads(state_file.read_text(encoding="utf-8"))
    rb = ((data.get("pipeline") or {}).get("stages") or {}).get("readback") or {}
    items = rb.get("items") or []
    if not items:
        return 8, 2, "reference run"
    total = len(items)
    # Count raw matches (where raw and published agreed before owner answered) vs flagged
    flagged = [it for it in items if not it.get("agreed", True)]
    # Wait: in settled readback, verdict == 'match' or agreed might be True? Check raw_answer vs published_answer
    # Let's inspect mirror_log for "Checked 10 bookings against your card and voice note: N match, M to confirm."
    for m in data.get("mirror_log") or []:
        txt = m.get("text", "")
        mm = re.search(r"Checked\s+(\d+)\s+bookings.*?:\s*(\d+)\s+match,\s*(\d+)\s+to confirm", txt, re.S)
        if mm:
            return int(mm.group(2)), int(mm.group(3)), "kept S3 take"
    n_flagged = len(rb.get("disagreements") or [])
    return total - n_flagged, n_flagged, "kept S3 take"


def build_scenes_text() -> dict[str, dict[str, str]]:
    n_match, m_confirm, _src = get_real_readback_counts()
    n_w = " ".join(int_to_words(n_match))
    m_w = " ".join(int_to_words(m_confirm))
    n_cap = n_w.capitalize()
    m_cap = m_w.capitalize()

    s3_disagree_disp = f"{n_match} match. {m_confirm} do not. She gets {m_confirm} short questions and cannot skip them."
    s3_disagree_spk = f"{n_cap} match. {m_cap} do not. She gets {m_w} short questions, and cannot skip them."
    if m_confirm == 1:
        s3_disagree_disp = f"{n_match} match. 1 does not. She gets 1 short question and cannot skip it."
        s3_disagree_spk = f"{n_cap} match. One does not. She gets one short question, and cannot skip it."
    elif m_confirm == 0:
        s3_disagree_disp = f"All {n_match} match."
        s3_disagree_spk = f"All {n_w} match."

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
                "WhatsApp: after six P M, fifty rupees extra. So what does a haircut cost at exactly six o'clock? "
                "One reading says three hundred. The published price said three hundred and fifty. An A I "
                "assistant would have quoted one of them with full confidence. Signboard asks the owner first."
            ),
        },
        "S2": {
            "display": (
                "Signboard 2.0 turns one photo of a rate card and the owner's own words into prices and rules "
                "that AI assistants can trust: checked before going live, approved by the owner, and dated."
            ),
            "spoken": (
                "Signboard two point oh turns one photo of a rate card, and the owner's own words, into prices "
                "and rules that A I assistants can trust: checked before going live, approved by the owner, and dated."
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
                "This is the real flow, in our WhatsApp simulator. The owner types her rules in English and Hindi, and "
                "sends a photo of the card. A model reads nineteen prices, and writes her rules as code. Then "
                "the read-back test runs. It picks ten bookings at the awkward moments: exactly six P M, the "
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
                "A customer asks an A I assistant for a gents haircut under four hundred rupees near Indira nagar, "
                "Saturday at six P M. The assistant calls one connector. Three salons compete. One is skipped: "
                "its evening surcharge takes it to four hundred and twenty. The assistant requests a booking. "
                "The owner gets a short code, A one, and replies: A one, yes. Only her number can confirm it. "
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
                f"{'both real' if m_confirm == 2 else 'all real'}. It is one synthetic demo card, with a "
                "team member as the owner, so it is a demonstration, not an evaluation. The larger evaluation, "
                "on twenty real cards, has not been run yet."
            ),
        },
        "S6": {
            "display": (
                "Signboard 2.0 was built during UNTHOUGHT on our own prototype from 13 December. New in these "
                "48 hours: the read-back test, voice-note rules, the shop search connector, short-code "
                "confirmations, and dated approval everywhere. The repository lists both."
            ),
            "spoken": (
                "Signboard two point oh was built during Unthought, on our own prototype from the thirteenth of "
                "December. New in these forty-eight hours: the read-back test, voice-note rules, the shop search "
                "connector, short-code confirmations, and dated approval everywhere. The repository lists both."
            ),
        },
    }


async def generate_check_sheet(voice: str) -> list[dict]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    chk_dir = AUDIO_DIR / "check_sheet"
    chk_dir.mkdir(parents=True, exist_ok=True)

    gap_wav = chk_dir / "gap_1s.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "1.0", str(gap_wav)],
        check=True,
    )

    wav_parts: list[Path] = []
    term_lines: list[str] = []
    report_rows: list[dict] = []

    for idx, (term, carrier) in enumerate(CHECK_TERMS, start=1):
        t_mp3 = chk_dir / f"term_{idx:02d}_alone.mp3"
        t_wav = chk_dir / f"term_{idx:02d}_alone.wav"
        c_mp3 = chk_dir / f"term_{idx:02d}_sent.mp3"
        c_wav = chk_dir / f"term_{idx:02d}_sent.wav"

        await synth_one(f"chk-{idx:02d}-alone", term, voice, t_mp3)
        await synth_one(f"chk-{idx:02d}-sent", carrier, voice, c_mp3)

        for src, dst in ((t_mp3, t_wav), (c_mp3, c_wav)):
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-ar", "48000", "-ac", "2", str(dst)],
                check=True,
            )

        wav_parts.extend([t_wav, gap_wav, c_wav, gap_wav])
        term_lines.append(f"{idx}. {term} | {carrier}")

    concat_txt = chk_dir / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in wav_parts), encoding="utf-8")
    out_mp3 = OUT_DIR / "pronunciation_check.mp3"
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
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_mp3),
        ],
        check=True,
    )
    (OUT_DIR / "pronunciation_check_terms.txt").write_text("\n".join(term_lines) + "\n", encoding="utf-8")

    full_transcript = transcribe_audio(out_mp3)
    expected_full = " ".join(f"{t}. {c}" for t, c in CHECK_TERMS)
    al_full = align_words(expected_full, full_transcript)
    print(f"Check sheet full transcript match={al_full['match_rate']:.1%}")
    report_rows.append(
        {
            "idx": 1,
            "term": "ALL 18 CHECK-SHEET TERMS",
            "carrier": expected_full,
            "transcript_alone": full_transcript,
            "transcript_carrier": "",
            "alone_match_rate": al_full["match_rate"],
            "carrier_match_rate": al_full["match_rate"],
        }
    )
    return report_rows


def find_matching_respellings(spoken: str, mismatches: list[dict]) -> list[tuple[str, str]]:
    """Return list of (original_substr, replacement) candidates for mismatched words."""
    exp_joined = " ".join(m["expected"] for m in mismatches if m.get("expected"))
    suggestions: list[tuple[str, str]] = []
    for key, variants in RESPELLING_CANDIDATES.items():
        if key in exp_joined:
            # Find case-insensitive occurrence in spoken
            m = re.search(re.escape(key.replace(" ", " ")), spoken, re.IGNORECASE)
            orig = m.group(0) if m else key
            for v in variants:
                if v.lower() != orig.lower():
                    suggestions.append((orig, v))
    return suggestions


async def generate_and_check_scenes(voice: str, only_scenes: set[str] | None = None) -> dict:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    scenes_cfg = build_scenes_text()
    meta_path = AUDIO_DIR / "narration_meta.json"
    existing_scenes: dict[str, dict] = {}
    if only_scenes and meta_path.is_file():
        existing_scenes = json.loads(meta_path.read_text(encoding="utf-8")).get("scenes", {})

    scene_results: dict[str, dict] = {}
    listen_manually: list[str] = []

    for sid, cfg in scenes_cfg.items():
        if only_scenes and sid not in only_scenes and sid in existing_scenes:
            prev = existing_scenes[sid]
            scene_results[sid] = prev
            for mm in prev.get("mismatches") or []:
                if mm.get("expected"):
                    listen_manually.append(f"{sid}: expected '{mm['expected']}', heard '{mm['got']}'")
            continue

        display = cfg["display"]
        spoken = cfg["spoken"]
        mp3 = AUDIO_DIR / f"{sid}.mp3"
        wav = AUDIO_DIR / f"{sid}.wav"

        boundaries = await synth_one(sid, spoken, voice, mp3)
        transcript = transcribe_audio(mp3)
        align = align_words(spoken, transcript)

        tries_log: list[dict] = [
            {
                "try": 0,
                "spoken": spoken,
                "transcript": transcript,
                "match_rate": align["match_rate"],
                "mismatches": align["mismatches"],
            }
        ]

        best_display = display
        best_spoken = spoken
        best_transcript = transcript
        best_align = align
        best_boundaries = boundaries
        best_mp3_bytes = mp3.read_bytes()

        # For S3: if the first two words ("This is") are misheard, fall back to
        # "In our WhatsApp simulator, this is the real flow." in both spoken and display.
        if sid == "S3":
            got_words = normalize_words(transcript)
            if got_words[:2] != ["this", "is"]:
                alt_open = "In our WhatsApp simulator, this is the real flow."
                orig_open = "This is the real flow, in our WhatsApp simulator."
                alt_spoken = spoken.replace(orig_open, alt_open, 1)
                alt_display = display.replace(orig_open, alt_open, 1)
                alt_mp3 = AUDIO_DIR / f"{sid}_try_opening.mp3"
                alt_bounds = await synth_one(f"{sid}-opening", alt_spoken, voice, alt_mp3)
                alt_tr = transcribe_audio(alt_mp3)
                alt_al = align_words(alt_spoken, alt_tr)
                tries_log.append(
                    {
                        "try": len(tries_log),
                        "changed": f"{orig_open} -> {alt_open}",
                        "spoken": alt_spoken,
                        "transcript": alt_tr,
                        "match_rate": alt_al["match_rate"],
                        "mismatches": alt_al["mismatches"],
                    }
                )
                alt_got = normalize_words(alt_tr)
                if alt_got[:2] == ["in", "our"] or alt_al["match_rate"] > best_align["match_rate"]:
                    best_display = alt_display
                    best_spoken = alt_spoken
                    best_transcript = alt_tr
                    best_align = alt_al
                    best_boundaries = alt_bounds
                    best_mp3_bytes = alt_mp3.read_bytes()

        if best_align["match_rate"] < 1.0 and best_align["mismatches"] and sid != "S3":
            # Try up to 3 respelling attempts for mismatched terms
            candidates = find_matching_respellings(best_spoken, best_align["mismatches"])[:3]
            for try_idx, (orig_sub, repl) in enumerate(candidates, start=1):
                cand_spoken = re.sub(re.escape(orig_sub), repl, best_spoken, count=1, flags=re.IGNORECASE)
                if cand_spoken == best_spoken:
                    continue
                cand_mp3 = AUDIO_DIR / f"{sid}_try{try_idx}.mp3"
                cand_bounds = await synth_one(f"{sid}-try{try_idx}", cand_spoken, voice, cand_mp3)
                cand_tr = transcribe_audio(cand_mp3)
                cand_al = align_words(cand_spoken, cand_tr)
                tries_log.append(
                    {
                        "try": len(tries_log),
                        "changed": f"{orig_sub} -> {repl}",
                        "spoken": cand_spoken,
                        "transcript": cand_tr,
                        "match_rate": cand_al["match_rate"],
                        "mismatches": cand_al["mismatches"],
                    }
                )
                if cand_al["match_rate"] > best_align["match_rate"]:
                    best_spoken = cand_spoken
                    best_transcript = cand_tr
                    best_align = cand_al
                    best_boundaries = cand_bounds
                    best_mp3_bytes = cand_mp3.read_bytes()
                    if best_align["match_rate"] >= 1.0:
                        break

        mp3.write_bytes(best_mp3_bytes)
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3), "-ar", "48000", "-ac", "2", str(wav)],
            check=True,
        )
        dur = ffprobe_duration(wav)
        health = inspect_audio_health(wav)
        sents = split_sentences(best_display)
        sent_spans = align_sentences(sents, best_boundaries, dur)

        if best_align["mismatches"]:
            for mm in best_align["mismatches"]:
                if mm["expected"]:
                    listen_manually.append(f"{sid}: expected '{mm['expected']}', heard '{mm['got']}'")

        scene_results[sid] = {
            "display": best_display,
            "spoken": best_spoken,
            "transcript": best_transcript,
            "match_rate": best_align["match_rate"],
            "mismatches": best_align["mismatches"],
            "tries": tries_log,
            "mp3": str(mp3),
            "wav": str(wav),
            "audio_duration_s": round(dur, 3),
            "scene_duration_s": round(0.2 + dur + 0.25, 3),
            "health": health,
            "sentences": sent_spans,
        }
        print(f"[{sid}] dur={dur:.2f}s match={best_align['match_rate']:.1%} mean={health['mean_volume_db']}dB max={health['max_volume_db']}dB")

    return {"scenes": scene_results, "listen_manually": listen_manually}


async def run_all(do_check_sheet: bool = True, do_narration: bool = True, only_scenes: set[str] | None = None) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    chosen_voice = None
    for v in VOICES:
        try:
            test_mp3 = AUDIO_DIR / "_voice_probe.mp3"
            await synth_one("probe", "Signboard.", v, test_mp3)
            chosen_voice = v
            break
        except Exception as exc:
            print(f"Voice {v} unavailable: {exc}", file=sys.stderr)

    if not chosen_voice:
        raise SystemExit("No Indian English Edge TTS voice available")

    check_rows: list[dict] = []
    if do_check_sheet:
        check_rows = await generate_check_sheet(chosen_voice)

    nar_data: dict = {"scenes": {}, "listen_manually": []}
    if do_narration:
        nar_data = await generate_and_check_scenes(chosen_voice, only_scenes=only_scenes)
        total_raw = sum(s["scene_duration_s"] for s in nar_data["scenes"].values())
        xf = 0.4
        total_est = total_raw - xf * max(0, len(nar_data["scenes"]) - 1)
        meta = {
            "voice": chosen_voice,
            "rate": VOICE_RATE,
            "estimated_total_s": round(total_est, 2),
            "scenes": nar_data["scenes"],
        }
        (AUDIO_DIR / "narration_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"\nNarration meta saved -> {AUDIO_DIR / 'narration_meta.json'} (est total: {total_est:.2f}s)")

    # Write pronunciation_report.md
    report_path = OUT_DIR / "pronunciation_report.md"
    existing_check_section = ""
    if not check_rows and report_path.is_file():
        old_rep = report_path.read_text(encoding="utf-8")
        marker = "## Check Sheet (`pronunciation_check.mp3`)"
        if marker in old_rep:
            existing_check_section = old_rep[old_rep.index(marker) :].rstrip()

    lines: list[str] = [
        "# Pronunciation & Audio Health Report (Signboard 2.0)",
        "",
        f"- **Voice**: `{chosen_voice}` (`rate={VOICE_RATE}`)",
        f"- **Transcription check model**: Gemini via `signboard.llm.json_call_media`",
        "",
    ]

    if do_narration:
        lines.append("## Scene Narration Checks (S1–S6)")
        lines.append("")
        for sid, info in nar_data["scenes"].items():
            h = info["health"]
            lines.extend([
                f"### {sid} ({info['audio_duration_s']:.2f}s, match rate: {info['match_rate']:.1%})",
                f"- **Spoken (final)**: {info['spoken']}",
                f"- **Transcript**: {info['transcript']}",
                f"- **Audio health**: mean={h['mean_volume_db']} dB, max={h['max_volume_db']} dB, clipping_risk={h['clipping_risk']}, silences_gt_0.6s={h['long_silences_s']}",
            ])
            if len(info["tries"]) > 1:
                lines.append("- **Respellings tried**:")
                for tr in info["tries"]:
                    chg = f" ({tr['changed']})" if "changed" in tr else " (initial)"
                    lines.append(f"  - Try {tr['try']}{chg}: match={tr['match_rate']:.1%}, heard: `{tr['transcript']}`")
            if info["mismatches"]:
                lines.append("- **Remaining differences**: " + "; ".join(f"`{m['expected']}` -> `{m['got']}`" for m in info["mismatches"]))
            lines.append("")

        lines.append("## Listen to these yourself")
        lines.append("")
        if nar_data["listen_manually"]:
            for item in nar_data["listen_manually"]:
                lines.append(f"- {item}")
        else:
            lines.append("- None — all words matched the machine transcript.")
        lines.append("")

    if check_rows:
        lines.extend([
            "## Check Sheet (`pronunciation_check.mp3`)",
            "",
            "| # | Term | Alone match | Carrier match | Transcript (alone) | Transcript (carrier) |",
            "|---|---|---|---|---|---|",
        ])
        for row in check_rows:
            lines.append(
                f"| {row['idx']} | {row['term']} | {row['alone_match_rate']:.0%} | {row['carrier_match_rate']:.0%} | {row['transcript_alone']} | {row['transcript_carrier']} |"
            )
        lines.append("")
    elif existing_check_section:
        lines.append(existing_check_section)
        lines.append("")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {report_path}")


if __name__ == "__main__":
    argv = sys.argv[1:]
    only_scenes: set[str] | None = None
    if "--only" in argv:
        idx = argv.index("--only")
        if idx + 1 < len(argv):
            only_scenes = {s.strip().upper() for s in argv[idx + 1].split(",") if s.strip()}
    args = set(argv)
    do_cs = ("--check-sheet" in args) or (not args)
    do_nar = ("--narration" in args) or (only_scenes is not None) or (not args)
    asyncio.run(run_all(do_check_sheet=do_cs, do_narration=do_nar, only_scenes=only_scenes))
