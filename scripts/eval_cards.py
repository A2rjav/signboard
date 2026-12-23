"""Evaluation harness for Signboard 2.0 (20 real rate cards vs hand-checked ground truth).

Evaluates:
1. Price & rule accuracy against hand-checked answers
2. Errors caught by the independent read-back test (raw AI vs published AI)
3. Raw photo + voice transcript AI vs Signboard AI

Expected JSONL manifest format (one JSON object per rate card):
{
  "card_id": "card_01",
  "shop_name": "Example Salon",
  "image_path": "eval_data/card_01.jpg",
  "voice_transcript": "Tuesday closed, after 7pm Rs 50 extra",
  "questions": [
    {
      "id": "q1",
      "question": "Gents haircut Saturday 6pm?",
      "service_id": "haircut",
      "variant": "Gents",
      "when_iso": "2026-12-26T18:00:00+05:30",
      "expected_price_inr": 300,
      "expected_available": true
    }
  ]
}

Usage:
    python scripts/eval_cards.py --manifest eval_data/cards.jsonl --out eval_data/results
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard import extract, readback, rules_gen
from signboard.models import ReadbackAnswer, ReadbackQuestion


@dataclass
class CardEvalResult:
    card_id: str
    total_questions: int
    raw_ai_correct: int
    signboard_correct: int
    readback_disagreements: int
    readback_caught_errors: int
    failures: list[str]


def score_answer(answer: ReadbackAnswer, expected: dict[str, Any]) -> bool:
    """Compare one model answer against a hand-checked ground-truth item."""
    exp_avail = expected.get("expected_available")
    if exp_avail is not None and answer.available is not None and bool(answer.available) != bool(exp_avail):
        return False
    exp_price = expected.get("expected_price_inr")
    if exp_price is not None:
        return answer.total_price_inr == int(exp_price)
    if exp_avail is not None:
        return answer.available is not None and bool(answer.available) == bool(exp_avail)
    return True


def summarize_results(results: list[CardEvalResult]) -> dict[str, Any]:
    total_cards = len(results)
    total_q = sum(r.total_questions for r in results)
    raw_ok = sum(r.raw_ai_correct for r in results)
    sb_ok = sum(r.signboard_correct for r in results)
    disagreements = sum(r.readback_disagreements for r in results)
    caught = sum(r.readback_caught_errors for r in results)
    return {
        "cards_evaluated": total_cards,
        "total_questions": total_q,
        "raw_ai_correct": raw_ok,
        "raw_ai_accuracy": round(raw_ok / total_q, 4) if total_q else 0.0,
        "signboard_correct": sb_ok,
        "signboard_accuracy": round(sb_ok / total_q, 4) if total_q else 0.0,
        "readback_disagreements": disagreements,
        "readback_caught_errors": caught,
        "cards": [asdict(r) for r in results],
    }


def evaluate_card(entry: dict[str, Any], work_dir: Path) -> CardEvalResult:
    """Run extraction, rules_gen, raw AI baseline, published Signboard AI, and read-back diff on one card."""
    card_id = str(entry["card_id"])
    image_path = Path(entry["image_path"])
    image_bytes = image_path.read_bytes()
    transcript = str(entry.get("voice_transcript") or "")
    q_items = list(entry.get("questions") or [])

    questions = [
        ReadbackQuestion(
            id=str(q["id"]),
            question=str(q["question"]),
            service_id=q.get("service_id"),
            variant=q.get("variant"),
            when_iso=q.get("when_iso"),
            category=str(q.get("category") or "pricing"),
        )
        for q in q_items
    ]

    spec = extract.extract_shop_spec(image_bytes)
    spec = spec.model_copy(update={"owner_rules_text": transcript, "voice_transcript": transcript})
    rules_src = rules_gen.generate_rules(spec, transcript)
    rules_path = work_dir / f"{card_id}_rules.py"
    rules_path.write_text(rules_src, encoding="utf-8")

    raw_answers = readback.answer_from_raw(
        questions,
        image_bytes=image_bytes,
        voice_transcript=transcript,
        owner_rules_text=transcript,
    )
    pub_answers = readback.answer_from_published(questions, spec, rules_path=rules_path)
    rb = readback.compare_readback_answers(questions, raw_answers, pub_answers)

    raw_map = {a.question_id: a for a in raw_answers}
    pub_map = {a.question_id: a for a in pub_answers}
    flagged_ids = {d.question_id for d in rb.disagreements}

    raw_ok = 0
    sb_ok = 0
    caught = 0
    failures: list[str] = []
    for q_exp in q_items:
        qid = str(q_exp["id"])
        r_ans = raw_map[qid]
        p_ans = pub_map[qid]
        r_pass = score_answer(r_ans, q_exp)
        p_pass = score_answer(p_ans, q_exp)
        if r_pass:
            raw_ok += 1
        if p_pass:
            sb_ok += 1
        else:
            failures.append(
                f"{qid}: {q_exp['question']} (expected price={q_exp.get('expected_price_inr')}, "
                f"avail={q_exp.get('expected_available')}; signboard got price={p_ans.total_price_inr}, avail={p_ans.available})"
            )
            if qid in flagged_ids:
                caught += 1

    return CardEvalResult(
        card_id=card_id,
        total_questions=len(q_items),
        raw_ai_correct=raw_ok,
        signboard_correct=sb_ok,
        readback_disagreements=len(rb.disagreements),
        readback_caught_errors=caught,
        failures=failures,
    )


def render_markdown_table(summary: dict[str, Any]) -> str:
    lines = [
        "# Signboard 2.0 Evaluation Results",
        "",
        f"- Cards evaluated: **{summary['cards_evaluated']}**",
        f"- Total hand-checked questions: **{summary['total_questions']}**",
        f"- Raw photo + voice AI accuracy: **{summary['raw_ai_correct']}/{summary['total_questions']}** ({summary['raw_ai_accuracy'] * 100:.1f}%)",
        f"- Signboard published accuracy: **{summary['signboard_correct']}/{summary['total_questions']}** ({summary['signboard_accuracy'] * 100:.1f}%)",
        f"- Read-back disagreements raised: **{summary['readback_disagreements']}**",
        f"- Errors caught by read-back test: **{summary['readback_caught_errors']}**",
        "",
        "| Card | Raw AI | Signboard | Disagreements | Caught | Failures |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for c in summary["cards"]:
        fails = "; ".join(c["failures"]) if c["failures"] else "—"
        lines.append(
            f"| `{c['card_id']}` | {c['raw_ai_correct']}/{c['total_questions']} | "
            f"{c['signboard_correct']}/{c['total_questions']} | {c['readback_disagreements']} | "
            f"{c['readback_caught_errors']} | {fails} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Signboard 2.0 on hand-checked rate cards")
    parser.add_argument("--manifest", required=True, help="Path to JSONL manifest of cards & hand-checked answers")
    parser.add_argument("--out", default="eval_results", help="Output directory for results.json and results.md")
    args = parser.parse_args()

    manifest_path = Path(args.manifest)
    if not manifest_path.is_file():
        print(f"Manifest not found: {manifest_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = out_dir / "rules"
    work_dir.mkdir(parents=True, exist_ok=True)

    entries = [
        json.loads(line)
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    results = [evaluate_card(e, work_dir) for e in entries]
    summary = summarize_results(results)

    (out_dir / "results.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    md = render_markdown_table(summary)
    (out_dir / "results.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
