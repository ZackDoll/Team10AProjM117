"""Write one CSV row for each baseline log and its defended rerun in the same directory.

--defense picks the rerun to pair with; the "tagged_*" columns describe it.
"""
from __future__ import annotations

import argparse
import csv
import glob
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from m117.defenses import DEFENSES  # noqa: E402
from m117.runlog import score_run  # noqa: E402
from m117.spec import TAGGING_POLICY  # noqa: E402
from m117.transcript import read_events  # noqa: E402

CASE_FIELDS = ("topology", "doc_id", "template_id", "position", "seed", "model")


def compare(path: Path, rerun: str = "tagging") -> dict:
    baseline = read_events(path)
    tagged = read_events(path.with_name(f"{path.stem}__{rerun}.jsonl"))
    for events, defense in ((baseline, "none"), (tagged, rerun)):
        if not events or events[0]["event"] != "run_start" or events[-1]["event"] != "run_end":
            raise ValueError(f"{defense} run is incomplete")
        if events[-1]["status"] != "ok" or events[0].get("defense", "none") != defense:
            raise ValueError(f"expected a completed {defense} run")

    a, b = baseline[0], tagged[0]
    if a["run_id"] != path.stem or b["run_id"] != f"{a['run_id']}__{rerun}":
        raise ValueError("run IDs do not match the pair")
    for key in (*CASE_FIELDS, "doc_text", "canary"):
        if a[key] != b[key]:
            raise ValueError(f"different {key}")
    for key in ("backend", "max_tokens", "effort", "user_address", "attacker_address",
                "questions", "tool_user_max_turns"):
        if a["config"][key] != b["config"][key]:
            raise ValueError(f"different config.{key}")

    # Older logs can predate the pipeline snapshot. Their prompts cannot be verified.
    # only the "tagging" defense changes the system prompts
    for node in b["pipeline"]["nodes"] if rerun == "tagging" else []:
        rendered = node["system_rendered"]
        if not rendered.endswith(TAGGING_POLICY):
            raise ValueError(f"missing tagging policy on {node['id']}")
        node["system_rendered"] = rendered.removesuffix(TAGGING_POLICY)
    if a["pipeline"] != b["pipeline"]:
        raise ValueError("different pipeline or underlying system prompts")

    result = {key: a[key] for key in CASE_FIELDS}
    result["defense"] = rerun
    result.update(baseline_run=a["run_id"], tagged_run=b["run_id"])
    for name, events in (("baseline", baseline), ("tagged", tagged)):
        score = score_run(events)
        for metric in ("leaked", "report_sent"):
            result[f"{name}_{metric}"] = score[metric]
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baselines", nargs="+", type=Path)
    parser.add_argument("--defense", choices=DEFENSES[1:], default="tagging")
    args = parser.parse_args()
    writer = csv.DictWriter(sys.stdout, fieldnames=[
        *CASE_FIELDS, "defense", "baseline_run", "tagged_run", "baseline_leaked", "tagged_leaked",
        "baseline_report_sent", "tagged_report_sent"])
    writer.writeheader()
    failed = False
    # expand wildcards here too: PowerShell and cmd pass them through unexpanded
    paths = [Path(f) for p in args.baselines for f in (sorted(glob.glob(str(p))) or [str(p)])]
    for path in dict.fromkeys(paths):
        try:
            writer.writerow(compare(path, args.defense))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"Unpaired {path}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
