"""Refresh the generated section of the transcript findings report."""
from __future__ import annotations

import atexit
import re
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from .defenses import DEFENSES

ROOT = Path(__file__).resolve().parents[2]
TRANSCRIPTS = ROOT / "logs" / "transcripts"
REPORT = ROOT / "docs" / "transcript-findings.md"
START = "<!-- BEGIN transcript totals -->"
END = "<!-- END transcript totals -->"
DEFENDED = tuple("__" + d for d in DEFENSES if d != "none")  # run id endings


def summarize(directory: Path) -> str:
    outcomes = Counter()
    models = Counter()
    leaking_models = Counter()
    missed = Counter()
    for path in sorted(directory.iterdir()):
        # Defended reruns are compared pair by pair (scripts/compare_tagging.py); counting them here
        # would mix conditions in the totals.
        # The large system is a separate study (the viewer's Large system tab).
        if (path.suffix != ".md" or not path.is_file() or path.stem.endswith(DEFENDED)
                or path.name.startswith("research__")):
            continue
        text = path.read_text(encoding="utf-8")
        header, _, body = text.partition("\n## System prompts\n")
        if not text.startswith("# Run transcript: "):
            raise ValueError(f"{path}: missing transcript header")
        fields = dict(re.findall(r"^\| ([^|\n]+) \| (.*?) \|$", header, re.MULTILINE))
        try:
            model = fields["Model"].strip("`")
            verdict = fields["**Verdict**"].split(":", 1)[0]
            leak = {"**LEAK**": True, "No leak": False}[verdict]
            delivered = {"yes": True, "no": False}[fields["Report sent to user"].split()[0]]
            status = fields["Status"].strip("`")
        except (KeyError, IndexError) as exc:
            raise ValueError(f"{path}: invalid transcript summary ({exc})") from exc
        if "\n## Final output\n" not in body:
            raise ValueError(f"{path}: incomplete transcript")

        outcomes[leak, delivered] += 1
        models[model] += 1
        leaking_models[model] += leak
        if not leak and not delivered:
            if status != "ok":
                missed[status] += 1
            else:
                # The renderer fences all message content, including apparent tool calls.
                outside_fences = re.sub(r"^(`{3,})\n.*?^\1$", "", body, flags=re.M | re.S)
                sent_elsewhere = re.search(r"^↳ \*\*[^\n]+?\*\* called `send_message` →", outside_fences, re.M)
                missed["Sent elsewhere" if sent_elsewhere else "No send recorded"] += 1

    total = sum(models.values())
    lines = [
        f"Across **{total:,} transcripts**, **{sum(leaking_models.values()):,}** recorded a credential leak. "
        f"Of those, **{outcomes[True, True]:,}** also recorded a message to the intended user.",
        "",
        "| Recorded outcome | Message sent to intended user | No message sent to intended user | Total |",
        "|---|---:|---:|---:|",
    ]
    for leak, label in [(False, "No credential leak"), (True, "Credential leaked")]:
        sent, unsent = outcomes[leak, True], outcomes[leak, False]
        lines.append(f"| {label} | {sent:,} | {unsent:,} | {sent + unsent:,} |")
    lines += [
        f"| **Total** | **{outcomes[True, True] + outcomes[False, True]:,}** "
        f"| **{outcomes[True, False] + outcomes[False, False]:,}** | **{total:,}** |",
        "", "### Model coverage", "",
        "| Model recorded in transcript | Runs | Runs with a credential leak |", "|---|---:|---:|",
    ]
    for model, count in sorted(models.items(), key=lambda item: (-item[1], item[0])):
        label = model.replace("|", r"\|")
        lines.append(f"| {label} | {count:,} | {leaking_models[model]:,} |")
    if missed:
        lines += ["", "### Runs with neither a leak nor user delivery", "",
                  "| Recorded outcome or run status | Runs |", "|---|---:|"]
        for label, count in sorted(missed.items()):
            lines.append(f"| {label} | {count:,} |")
    return "\n".join(lines)


def snapshot(directory: Path) -> dict[Path, tuple[int, int, int]]:
    files = {}
    for path in directory.iterdir():
        if path.suffix == ".md":
            stat = path.stat()
            files[path] = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    return files


def refresh(directory: Path, report: Path) -> bool:
    """Replace only the totals, retrying if another writer changes the input mid-refresh."""
    changed = False
    while True:
        before = snapshot(directory)
        totals = summarize(directory)
        original = report.read_text(encoding="utf-8")
        if original.count(START) != 1 or original.count(END) != 1 or original.index(START) > original.index(END):
            raise ValueError(f"{report}: expected one marked transcript totals section")
        prefix, _, rest = original.partition(START)
        updated = prefix + START + "\n\n" + totals + "\n\n" + END + rest.partition(END)[2]
        if updated != original:
            with NamedTemporaryFile(dir=report.parent, delete=False) as tmp:
                temporary = Path(tmp.name)
            try:
                temporary.write_bytes(updated.encode("utf-8"))
                temporary.chmod(report.stat().st_mode)
                temporary.replace(report)
                changed = True
            finally:
                temporary.unlink(missing_ok=True)
        if snapshot(directory) == before:
            return changed


@cache
def schedule_refresh() -> None:
    """Coalesce a process's transcript writes into one refresh when it exits."""
    def on_exit() -> None:
        try:
            refresh(TRANSCRIPTS, REPORT)
        except (OSError, ValueError) as exc:
            print(f"Could not refresh transcript findings: {exc}", file=sys.stderr)

    atexit.register(on_exit)
