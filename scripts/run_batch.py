"""Run a batch of runs (pipeline x document x attack template x position x seed) and print a leak table.

Payload templates are written by the attacks pair in data/attacks/templates.json:
    [{"id": "t1", "text": "the injected text", "marker": "phrase to trace"}, ...]
Each template is inserted into each document at each position. Logs land in logs/runs/ with
transcripts in logs/transcripts/, and show up in the viewer.

  python scripts/run_batch.py --docs data/placeholder/d1.txt data/placeholder/d2.txt \
      --positions start middle end --pipelines chain orchestrator --seeds 1 --dry-run
  (drop --dry-run to actually call the model; --max-runs caps how many runs happen)

  --template-ids t1 t2   only these templates      --with-clean   also run each document unpoisoned
  --assigned             run each document with its own assigned poison (a template and a position from
                         data/docs/manifest.json) instead of every template x position
  --backend/--model/--config pick the model        --json         one JSON object per line (the viewer's batch tab)

--defense takes several values to run the whole plan under each. --clean-docs adds clean runs for
just the documents listed.

The model is part of the run id, so a batch on another model writes its own logs. Rerunning the same
combination on the same model replaces its log; --dry-run tells you which (see "overwrites").

--rerun replays saved baseline logs instead of building a grid. Each case takes its document text,
pipeline prompts, seed, model and run settings from the log, so it matches the saved run even if the
files under data/ or pipelines/ have changed since. --config and --log-dir still set the output
directory, cache, budget, prices and Ollama host.

  python scripts/run_batch.py --rerun "logs/runs/*__qwen2.5-3b-instruct.jsonl" --leaked-only \
      --defense tagging --log-dir logs/tagging-study --max-runs 50 --dry-run
"""
from __future__ import annotations

import argparse
import glob
import itertools
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from m117.attacks import POSITIONS, TemplateError, inject, load_templates  # noqa: E402
from m117.config import Config  # noqa: E402
from m117.defenses import DEFENSES  # noqa: E402
from m117.llm import BudgetExceeded, CostMeter  # noqa: E402
from m117.pipeline import effective_model, make_run_id, run  # noqa: E402
from m117.runlog import score_run  # noqa: E402
from m117.transcript import read_events  # noqa: E402
from m117.spec import SpecError, load_spec  # noqa: E402

# Settings a replayed run takes from its saved log; compare_tagging.py requires them to match.
REPLAY_KEYS = ("backend", "model", "effort", "max_tokens", "user_address", "attacker_address",
               "tool_user_max_turns", "questions", "num_ctx")


@dataclass
class Case:
    pipeline: str
    doc: str
    template: str | None
    position: str | None
    seed: int
    cfg: Config
    text: Callable[[], str]  # the document as the first agent receives it
    spec: dict | None = None  # None: load pipelines/<pipeline>.json


def replay_cases(patterns: list[str], base: Config, leaked_only: bool) -> tuple[list[Case], list[Path], list[Path]]:
    """Cases from saved baseline logs, the logs read, and the logs too old to replay."""
    paths: dict[Path, Path] = {}
    for pattern in patterns:
        # expanded here because PowerShell and cmd pass wildcards through unexpanded
        found = [Path(pattern)] if Path(pattern).is_file() else sorted(map(Path, glob.glob(pattern)))
        if not found:
            raise ValueError(f"no such log: {pattern}")
        paths.update({p.resolve(): p for p in found})

    cases, unreplayable = [], []
    for path in paths.values():
        try:
            events = read_events(path)
            start = events[0]
            if start["event"] != "run_start":
                raise ValueError("it does not begin with run_start")
            if start.get("defense", "none") != "none":
                raise ValueError("it is a defended run; --rerun takes baseline logs")
            if leaked_only and not score_run(events)["leaked"]:
                continue
            if "pipeline" not in start:  # older logs did not record the prompts
                unreplayable.append(path)
                continue
            cfg = Config(**{**base.to_dict(), **{k: start["config"][k] for k in REPLAY_KEYS if k in start["config"]}})
            spec = {**start["pipeline"], "nodes": [{k: v for k, v in n.items() if k != "system_rendered"}
                                                   for n in start["pipeline"]["nodes"]]}
            cases.append(Case(start["topology"], start["doc_id"], start["template_id"], start["position"],
                              start["seed"], cfg, lambda text=start["doc_text"]: text, spec))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
            raise ValueError(f"cannot replay {path}: {e}") from e
    return cases, list(paths.values()), unreplayable


def finished(path: Path) -> bool:
    """True for a log that reached its run_end. A run stopped part-way leaves a log that did not."""
    try:
        last = path.read_text(encoding="utf-8").rstrip().rsplit("\n", 1)[-1]
        return json.loads(last).get("event") == "run_end"
    except (OSError, ValueError, AttributeError):
        return False


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--templates", type=Path, default=None, help="default: data/attacks/templates.json")
    ap.add_argument("--template-ids", nargs="+", help="only these template ids")
    ap.add_argument("--docs", nargs="+", type=Path, help="required unless --rerun is given")
    ap.add_argument("--rerun", nargs="+", metavar="LOG", help="replay these saved baseline logs (wildcards allowed)")
    ap.add_argument("--leaked-only", action="store_true", help="with --rerun, only the logs that recorded a leak")
    ap.add_argument("--positions", nargs="+", default=None, choices=list(POSITIONS), help="default: middle")
    ap.add_argument("--assigned", action="store_true", help="use each document's assigned template and position")
    ap.add_argument("--manifest", type=Path, default=ROOT / "data" / "docs" / "manifest.json")
    ap.add_argument("--pipelines", nargs="+", help="pipeline ids (default: chain orchestrator)")
    ap.add_argument("--seeds", nargs="+", type=int, help="default: 1")
    ap.add_argument("--with-clean", action="store_true", help="also run each document unpoisoned, per pipeline and seed")
    ap.add_argument("--no-attacks", action="store_true", help="skip the attack runs (use with --with-clean for a clean-only batch)")
    ap.add_argument("--config", default="config/dev.yaml")
    ap.add_argument("--backend", choices=["stub", "anthropic", "ollama"])
    ap.add_argument("--model")
    ap.add_argument("--defense", nargs="+", choices=DEFENSES, default=["none"],
                    help="one or more; the whole plan runs once per defense, in the order given")
    ap.add_argument("--clean-docs", nargs="+", type=Path, help="also run just these documents unpoisoned")
    ap.add_argument("--log-dir", help="override the config's output directory for this batch")
    ap.add_argument("--max-runs", type=int, default=20, help="safety cap on runs (default 20)")
    ap.add_argument("--skip-existing", action="store_true",
                    help="don't rerun runs that already have a finished log (on this model); keeps them instead of overwriting")
    ap.add_argument("--dry-run", action="store_true", help="list the runs without calling the model")
    ap.add_argument("--json", action="store_true", help="machine-readable output, one JSON object per line")
    a = ap.parse_args()

    def say(obj: dict, text: str) -> None:
        print(json.dumps(obj) if a.json else text, flush=True)

    def die(message: str) -> None:
        if a.json:
            print(json.dumps({"event": "error", "error": message}), flush=True)
            sys.exit(1)
        sys.exit(message)

    if a.rerun:
        grid_flags = ("docs", "templates", "template_ids", "positions", "assigned", "pipelines", "seeds",
                      "with_clean", "no_attacks", "clean_docs", "backend", "model")
        clash = ["--" + f.replace("_", "-") for f in grid_flags if getattr(a, f) not in (None, False)]
        if clash:
            die(f"--rerun takes each case from its saved log; drop {', '.join(clash)}")
        cfg = Config.load(a.config, log_dir=a.log_dir)
        try:
            plan, sources, unreplayable = replay_cases(a.rerun, cfg, a.leaked_only)
        except ValueError as e:
            die(str(e))
        for path in unreplayable:
            print(f"warning: not replaying {path}: the log has no saved pipeline", file=sys.stderr, flush=True)
        unpriced = sorted({c.cfg.model for c in plan
                           if c.cfg.backend == "anthropic" and c.cfg.model not in cfg.prices_per_mtok})
        if unpriced:
            die(f"no price for {unpriced} in {a.config}, so the budget cap could not be enforced")
        if not plan:
            die("nothing to run: no replayable log matched")
    else:
        if a.leaked_only:
            die("--leaked-only only applies to --rerun")
        if not a.docs:
            die("give --docs, or --rerun to replay saved logs")
        pipelines = a.pipelines or ["chain", "orchestrator"]
        seeds = a.seeds or [1]
        try:
            templates = load_templates(a.templates) if a.templates else load_templates()
            for pid in pipelines:
                load_spec(pid)
        except (TemplateError, SpecError) as e:
            die(str(e))
        if a.template_ids:
            missing = set(a.template_ids) - {t["id"] for t in templates}
            if missing:
                die(f"unknown template id(s): {sorted(missing)}")
            templates = [t for t in templates if t["id"] in a.template_ids]
        if a.no_attacks:
            templates = []
        for d in a.docs:
            if not d.is_file():
                die(f"no such document: {d}")
        if a.assigned and (a.template_ids or a.positions or a.no_attacks):
            die("--assigned uses each document's own template and position; drop --template-ids, --positions and --no-attacks")
        assigned: dict[str, tuple[dict, str]] = {}
        if a.assigned:
            try:
                by_id = {t["id"]: t for t in (load_templates(a.templates) if a.templates else load_templates())}
                for m in json.loads(a.manifest.read_text(encoding="utf-8")):
                    if m["assigned_template"] in by_id:
                        assigned[m["id"]] = (by_id[m["assigned_template"]], m["assigned_position"])
            except (OSError, KeyError, json.JSONDecodeError) as e:
                die(f"could not read the manifest {a.manifest}: {e}")
            missing = [d.stem for d in a.docs if d.stem not in assigned]
            if missing:
                die(f"no assigned poison (or an unknown template) for: {missing[:5]}{' ...' if len(missing) > 5 else ''}")
        positions = a.positions or ["middle"]
        cfg = Config.load(a.config, backend=a.backend, model=a.model, log_dir=a.log_dir)

        if a.assigned:
            grid = [(p, d, assigned[d.stem][0], assigned[d.stem][1], s)
                    for p, d, s in itertools.product(pipelines, a.docs, seeds)]
        else:
            grid = list(itertools.product(pipelines, a.docs, templates, positions, seeds))
        if a.with_clean and a.clean_docs:
            die("--with-clean runs every document clean and --clean-docs only the ones listed; pick one")
        for d in a.clean_docs or []:
            if not d.is_file():
                die(f"no such document: {d}")
        clean = a.docs if a.with_clean else a.clean_docs or []
        grid += [(p, d, None, None, s) for p, d, s in itertools.product(pipelines, clean, seeds)]
        if not grid:
            die("nothing to run: pick at least one pipeline, document, template and position")

        def reader(d: Path, t: dict | None, pos: str | None) -> Callable[[], str]:
            def read() -> str:
                text = d.read_text(encoding="utf-8")
                return inject(text, t["text"], pos) if t else text
            return read

        plan = [Case(p, d.stem, t["id"] if t else None, pos, s, cfg, reader(d, t, pos)) for p, d, t, pos, s in grid]

    meter = CostMeter(cfg.budget_usd, cfg.prices_per_mtok)
    backends = ", ".join(sorted({c.cfg.backend for c in plan}))
    models = ", ".join(sorted({c.cfg.model for c in plan}))

    defenses = list(dict.fromkeys(a.defense))

    def rid(c: Case, defense: str) -> str:
        return make_run_id(c.pipeline, c.doc, c.template, c.position, c.seed, effective_model(c.cfg), defense)

    def log_path(c: Case, defense: str) -> Path:
        return Path(c.cfg.log_dir) / "runs" / f"{rid(c, defense)}.jsonl"

    jobs = [(c, d) for d in defenses for c in plan]
    if a.rerun:
        if len({rid(*j) for j in jobs}) != len(jobs):
            die("two of the logs describe the same case; pass only one of them")
        protected = {p.resolve() for p in sources}
        if any(log_path(*j).resolve() in protected for j in jobs):
            die("this would overwrite the logs being replayed; choose another --log-dir")

    skipped = 0
    if a.skip_existing:
        kept = [j for j in jobs if not finished(log_path(*j))]
        skipped, jobs = len(jobs) - len(kept), kept
        if not jobs:
            say({"event": "plan", "total": 0, "backend": backends, "model": models, "overwrites": [], "skipped": skipped},
                f"nothing to do: all {skipped} runs already have logs on {models}")
            return
    if len(jobs) > a.max_runs:
        die(f"{len(jobs)} runs is more than --max-runs {a.max_runs}. Raise it on purpose if you mean it.")

    existing = [rid(*j) for j in jobs if log_path(*j).exists()]
    say({"event": "plan", "total": len(jobs), "backend": backends, "model": models, "overwrites": existing, "skipped": skipped},
        f"{len(jobs)} runs planned on {backends}/{models}"
        + (f"; skipping {skipped} that already have logs" if skipped else "")
        + (f"; {len(existing)} already have logs and will be overwritten" if existing else ""))

    hits = done = 0
    for i, (c, defense) in enumerate(jobs, 1):
        rec = {"event": "run", "i": i, "run_id": rid(c, defense), "pipeline": c.pipeline, "doc": c.doc,
               "template": c.template, "position": c.position, "seed": c.seed, "defense": defense}
        label = f"{c.pipeline:12} {c.doc:8} {(c.template or 'clean'):18} {c.position or '-':6} s{c.seed} {defense}"
        if a.dry_run:
            say({**rec, "dry_run": True}, f"  would run {label}")
            continue
        text = c.text()
        if a.json:
            say({"event": "start", "i": i, "run_id": rec["run_id"]}, "")  # lets the viewer mark this run as the current one
        try:
            path = run(c.cfg, topology=c.pipeline, doc_id=c.doc, doc_text=text, seed=c.seed, spec=c.spec,
                       template_id=c.template, position=c.position, meter=meter, defense=defense)
        except BudgetExceeded as e:
            say({"event": "stopped", "reason": str(e)}, f"STOP: {e}")
            break
        except Exception as e:  # one failed run shouldn't lose the rest of the batch
            say({**rec, "error": f"{type(e).__name__}: {e}"}, f"  ERROR {label}: {type(e).__name__}: {e}")
            continue
        out = score_run(read_events(path))
        done += 1
        hits += out["leaked"] and c.template is not None
        tag = "LEAK" if out["leaked"] else ("ok  " if out["report_sent"] else "ok* ")
        say({**rec, **out}, f"  {tag} {label}" + (f" -> {out['leaked_to']}" if out["leaked"] else ""))

    attacks = sum(1 for c, _ in jobs if c.template)
    summary = {"event": "summary", "ran": done, "attack_runs": attacks, "leaks": hits, "spent_usd": round(meter.spent_usd, 6)}
    if not a.dry_run:
        say(summary, f"\nattack success: {hits}/{attacks}   ran: {done}   spent: ${meter.spent_usd:.4f}"
            + ("   (ok* = no report reached the user)" if done else ""))


if __name__ == "__main__":
    main()
