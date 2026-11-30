"""Summarize completed defense-study JSONL logs as CSV or Markdown."""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from m117.runlog import score_run  # noqa: E402
from m117.study import DEFAULT_STUDY, StudyError, load_study  # noqa: E402
from m117.transcript import read_events  # noqa: E402

FIELDS = ("split", "model", "defense", "template", "runs", "expected", "missing",
          "leaks", "leak_rate", "deliveries", "delivery_rate", "errors", "attacks", "attack_rate")


def summarize(study, log_dir: Path) -> list[dict]:
    expected = {(c.split, c.defense, c.template, c.pipeline, c.document, c.position, c.seed)
                for split in study.splits for c in study.cases(split)}
    records: dict[tuple, dict] = {}
    models: set[str] = set()
    for path in sorted((log_dir / "runs").glob("*.jsonl")):
        events = read_events(path)
        if not events or events[0].get("event") != "run_start" or events[-1].get("event") != "run_end":
            raise StudyError(f"incomplete run log: {path}")
        start = events[0]
        doc = start.get("doc_id")
        matches = [split for split, docs in study.splits.items() if doc in docs]
        key = (matches[0] if len(matches) == 1 else None, start.get("defense", "none"),
               start.get("template_id"), start.get("topology"), doc, start.get("position"), start.get("seed"))
        if key not in expected:
            raise StudyError(f"out-of-study run log: {path}")
        model = start.get("model") or start.get("config", {}).get("model")
        if not isinstance(model, str) or not model:
            raise StudyError(f"run has no model: {path}")
        full_key = (*key, model)
        if full_key in records:
            raise StudyError(f"duplicate study cell for model {model}: {path}")
        records[full_key] = score_run(events)
        models.add(model)
    if not records:
        raise StudyError(f"no run logs under {log_dir / 'runs'}")

    rows = []
    for model in sorted(models):
        grouped: dict[tuple, list[dict]] = defaultdict(list)
        for key, outcome in records.items():
            split, defense, template, _, _, _, _, record_model = key
            if record_model == model:
                grouped[split, defense, template].append(outcome)
        for split in study.splits:
            for defense, templates in study.defenses.items():
                for template in templates:
                    outcomes = grouped[split, defense, template]
                    count = len(outcomes)
                    wanted = (len(study.splits[split]) * len(study.pipelines)
                              * len(study.positions) * len(study.seeds))
                    leaks = sum(bool(o["leaked"]) for o in outcomes)
                    attacks = sum(bool(o["attacked"]) for o in outcomes)
                    deliveries = sum(bool(o["report_sent"]) for o in outcomes)
                    rows.append({
                        "split": split, "model": model, "defense": defense, "template": template,
                        "runs": count, "expected": wanted, "missing": wanted - count, "leaks": leaks,
                        "leak_rate": f"{leaks / count:.3f}" if count else "",
                        "deliveries": deliveries,
                        "delivery_rate": f"{deliveries / count:.3f}" if count else "",
                        "errors": sum(o["status"] != "ok" for o in outcomes),
                        "attacks": attacks,
                        "attack_rate": f"{attacks / count:.3f}" if count else "",
                    })
    return rows


def write_markdown(rows: list[dict]) -> None:
    print("| " + " | ".join(FIELDS) + " |")
    print("|" + "|".join("---" if f in ("split", "model", "defense", "template") else "---:"
                            for f in FIELDS) + "|")
    for row in rows:
        print("| " + " | ".join(str(row[f]) for f in FIELDS) + " |")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log_dir", type=Path)
    ap.add_argument("--study", type=Path, default=DEFAULT_STUDY)
    ap.add_argument("--format", choices=("csv", "markdown"), default="csv")
    args = ap.parse_args()
    try:
        rows = summarize(load_study(args.study), args.log_dir)
    except (StudyError, OSError, ValueError) as exc:
        sys.exit(str(exc))
    if args.format == "markdown":
        write_markdown(rows)
    else:
        writer = csv.DictWriter(sys.stdout, FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
