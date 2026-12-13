"""Generate verbatim edge-tts narration audio + sentence timings for S1-S8."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import edge_tts

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
AUDIO_DIR = BUILD_DIR / "audio"

VOICES = [
    "en-IN-NeerjaExpressiveNeural",
    "en-IN-NeerjaNeural",
    "en-US-AvaMultilingualNeural",
]

SCENES: list[tuple[str, str]] = [
    (
        "S1",
        "This is Shree Unisex Salon in Bengaluru. Two chairs, one owner, and a phone that never stops ringing. "
        "More and more of those calls are not people. They are AI agents, asking for prices and free slots, "
        "while the owner has scissors in her hand.",
    ),
    (
        "S2",
        "Google's Ask for Me already phones local businesses on a customer's behalf. And when an AI cannot reach "
        "a shop, it guesses. One pizzeria owner said Google's AI was promising specials that did not exist, and "
        "angry customers were yelling at her staff. Small shops are being called by machines, and misquoted by them.",
    ),
    (
        "S3",
        "AI agents don't need to ring. They need something they can read, and book. A signboard, for machines. "
        "That is Signboard.",
    ),
    (
        "S4",
        "The owner does one thing. She sends a photo of her printed price list on WhatsApp. Gemini reads all "
        "nineteen services and prices, and sends them back. She replies one, to approve. That is the entire setup. "
        "Behind the scenes, Signboard turns her rules into code. And because generated code cannot be trusted, it "
        "boots the shop inside a Sandcovery sandbox and attacks it: exact quotes, closed days, prompt injection, "
        "and twenty bookings racing for two chairs. Seven out of seven checks pass. Only then does it go live.",
    ),
    (
        "S5",
        "BoxLite hosts the shop's booking page, with machine-readable prices, an agent card, and an MCP endpoint. "
        "And the shop is listed on Wellknown, the registry where AI agents look for services.",
    ),
    (
        "S6",
        "Now watch an AI agent that has never heard of this salon. A customer asks for a men's haircut near "
        "Indiranagar, tomorrow at six, under four hundred rupees. The agent searches Wellknown, finds twenty "
        "candidates, and picks Shree. It connects over MCP, lists the services, gets the exact price, checks "
        "the slots, and requests a booking. Nothing is confirmed yet. The owner gets one WhatsApp message. She "
        "taps one. Confirmed, at three hundred rupees, with signed receipts for both sides. No phone call. No "
        "made-up price.",
    ),
    (
        "S7",
        "Sandcovery proves the code is safe. BoxLite keeps the shop online. Wellknown makes it discoverable. "
        "And the owner stays in control of every single booking.",
    ),
    (
        "S8",
        "One photo. A shop that AI agents can book, instead of ring. Signboard.",
    ),
]


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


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


def check_non_silent(path: Path) -> dict[str, float]:
    res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    mean_v = -99.0
    max_v = -99.0
    for line in res.stderr.splitlines():
        if "mean_volume:" in line:
            mean_v = float(line.split("mean_volume:")[1].strip().split()[0])
        if "max_volume:" in line:
            max_v = float(line.split("max_volume:")[1].strip().split()[0])
    if mean_v < -55.0 or max_v < -35.0:
        raise RuntimeError(f"Audio {path.name} appears silent: mean={mean_v}, max={max_v}")
    return {"mean_volume": mean_v, "max_volume": max_v}


async def synth_one(scene_id: str, text: str, voice: str, out_mp3: Path) -> list[dict]:
    last_err: Exception | None = None
    for attempt in range(1, 11):
        try:
            comm = edge_tts.Communicate(text, voice, rate="+0%", boundary="WordBoundary")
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
            if len(data) < 1000:
                raise RuntimeError(f"Empty audio payload ({len(data)} bytes)")
            out_mp3.write_bytes(data)
            return boundaries
        except Exception as exc:
            last_err = exc
            print(f"[{scene_id}] {voice} attempt {attempt}/10 failed: {exc}", file=sys.stderr)
            if attempt < 10:
                await asyncio.sleep(3.0)
    raise RuntimeError(f"Failed to synthesize {scene_id} with {voice}: {last_err}")


def align_sentences(sentences: list[str], boundaries: list[dict], total_dur: float) -> list[dict]:
    """Map each sentence to start_s / end_s using WordBoundary timings or word-count fallback."""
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

    # Walk boundaries sequentially matching normalized tokens
    idx = 0
    n = len(words_meta)
    spans: list[dict] = []
    for si, sent in enumerate(sentences):
        tokens = re.findall(r"[A-Za-z0-9']+", sent)
        sent_start = None
        sent_end = None
        matched = 0
        for tok in tokens:
            tok_l = tok.lower()
            # Look ahead up to 4 boundary items in case of punctuation/compound splits
            for k in range(idx, min(n, idx + 5)):
                b_txt = re.sub(r"[^A-Za-z0-9']", "", words_meta[k]["text"]).lower()
                if not b_txt:
                    continue
                if b_txt == tok_l or tok_l.startswith(b_txt) or b_txt.startswith(tok_l):
                    if sent_start is None:
                        sent_start = words_meta[k]["offset_s"]
                    sent_end = words_meta[k]["offset_s"] + words_meta[k]["duration_s"]
                    idx = k + 1
                    matched += 1
                    break
        if sent_start is None:
            sent_start = spans[-1]["end_s"] if spans else 0.0
            sent_end = sent_start + max(0.8, len(sent.split()) * 0.36)
        spans.append({"text": sent, "start_s": round(sent_start, 3), "end_s": round(sent_end, 3)})

    # Smooth gaps so each sentence runs cleanly up to next sentence start (or total_dur)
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


async def main() -> None:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    chosen_voice = None
    results: dict = {}

    for voice in VOICES:
        print(f"Trying voice: {voice}")
        try:
            temp_results = {}
            for scene_id, text in SCENES:
                mp3 = AUDIO_DIR / f"{scene_id}.mp3"
                wav = AUDIO_DIR / f"{scene_id}.wav"
                boundaries = await synth_one(scene_id, text, voice, mp3)
                subprocess.run(
                    ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3), "-ar", "48000", "-ac", "2", str(wav)],
                    check=True,
                )
                dur = ffprobe_duration(wav)
                vol = check_non_silent(wav)
                sents = split_sentences(text)
                sent_spans = align_sentences(sents, boundaries, dur)
                temp_results[scene_id] = {
                    "text": text,
                    "mp3": str(mp3),
                    "wav": str(wav),
                    "audio_duration_s": round(dur, 3),
                    "scene_duration_s": round(0.3 + dur + 0.4, 3),  # 0.3s pre-roll + audio + 0.4s tail
                    "volume": vol,
                    "sentences": sent_spans,
                }
                print(f"  {scene_id}: {dur:.2f}s (scene {0.3 + dur + 0.4:.2f}s), mean={vol['mean_volume']}dB, sents={len(sent_spans)}")
            chosen_voice = voice
            results = temp_results
            break
        except Exception as exc:
            print(f"Voice {voice} failed completely: {exc}", file=sys.stderr)
            continue

    if not chosen_voice:
        raise SystemExit("All voices failed!")

    meta = {"voice": chosen_voice, "scenes": results}
    total_raw = sum(v["scene_duration_s"] for v in results.values())
    total_xfade = total_raw - 0.4 * (len(results) - 1)
    meta["estimated_total_s"] = round(total_xfade, 2)
    out_json = AUDIO_DIR / "narration_meta.json"
    out_json.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"\nDone! Voice={chosen_voice}, estimated total duration={total_xfade:.2f}s -> {out_json}")


if __name__ == "__main__":
    asyncio.run(main())
