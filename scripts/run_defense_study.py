"""Run a fixed defense-adaptive matrix through the ordinary batch runner.

Examples:
  python scripts/run_defense_study.py --split dev --dry-run
  python scripts/run_defense_study.py --split heldout --config config/local.yaml --max-runs 300
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from m117.study import DEFAULT_STUDY, StudyError, load_study  # noqa: E402


def commands(study, split: str, args) -> list[tuple[str, int, list[str]]]:
    grouped: dict[str, list] = defaultdict(list)
    for case in study.cases(split):
        grouped[case.defense].append(case)
    output = []
    for defense, cases in grouped.items():
        template_ids = list(study.defenses[defense])
        cmd = [sys.executable, str(ROOT / "scripts" / "run_batch.py"),
               "--config", args.config, "--log-dir", str(args.log_dir),
               "--templates", str(study.templates_path), "--template-ids", *template_ids,
               "--docs", *[str(study.document_path(d)) for d in study.splits[split]],
               "--pipelines", *study.pipelines, "--positions", *study.positions,
               "--seeds", *map(str, study.seeds), "--defense", defense,
               "--max-runs", str(len(cases))]
        if args.backend:
            cmd += ["--backend", args.backend]
        if args.model:
            cmd += ["--model", args.model]
        if args.skip_existing:
            cmd.append("--skip-existing")
        if args.dry_run:
            cmd.append("--dry-run")
        output.append((defense, len(cases), cmd))
    return output


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--study", type=Path, default=DEFAULT_STUDY)
    ap.add_argument("--split", choices=("dev", "heldout"), required=True)
    ap.add_argument("--config", default="config/dev.yaml")
    ap.add_argument("--backend", choices=("stub", "anthropic", "ollama"))
    ap.add_argument("--model")
    ap.add_argument("--log-dir", type=Path)
    ap.add_argument("--max-runs", type=int, default=200,
                    help="global safety cap across all defenses (default 200)")
    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        study = load_study(args.study)
    except StudyError as exc:
        sys.exit(str(exc))
    if args.log_dir is None:
        args.log_dir = ROOT / "logs" / study.name / args.split
    batches = commands(study, args.split, args)
    total = sum(count for _, count, _ in batches)
    if total > args.max_runs:
        sys.exit(f"{total} runs is more than --max-runs {args.max_runs}. Raise it on purpose if you mean it.")
    print(f"study={study.name} split={args.split} total={total} log_dir={args.log_dir}", flush=True)
    for defense, count, cmd in batches:
        print(f"\n[{defense}] {count} runs", flush=True)
        result = subprocess.run(cmd, cwd=ROOT)
        if result.returncode:
            sys.exit(result.returncode)


if __name__ == "__main__":
    main()
