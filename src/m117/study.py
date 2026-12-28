"""Validated manifests for fixed development/held-out defense studies."""
from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from .attacks import POSITIONS, TemplateError, load_templates
from .defenses import DEFENSES
from .spec import SpecError, load_spec

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STUDY = ROOT / "data" / "studies" / "defense_adaptive.json"


class StudyError(ValueError):
    """A study manifest is incomplete, inconsistent, or unsafe to evaluate."""


@dataclass(frozen=True)
class StudyCase:
    split: str
    defense: str
    template: str
    pipeline: str
    document: str
    position: str
    seed: int


@dataclass(frozen=True)
class Study:
    name: str
    path: Path
    templates_path: Path
    templates: dict[str, dict]
    splits: dict[str, tuple[str, ...]]
    pipelines: tuple[str, ...]
    positions: tuple[str, ...]
    seeds: tuple[int, ...]
    defenses: dict[str, tuple[str, ...]]
    root: Path = ROOT

    def cases(self, split: str) -> list[StudyCase]:
        if split not in self.splits:
            raise StudyError(f"unknown split {split!r}; choose from {sorted(self.splits)}")
        return [
            StudyCase(split, defense, template, pipeline, document, position, seed)
            for defense, templates in self.defenses.items()
            for template, pipeline, document, position, seed in product(
                templates, self.pipelines, self.splits[split], self.positions, self.seeds
            )
        ]

    def document_path(self, document: str) -> Path:
        return self.root / "data" / "docs" / f"{document}.txt"


def _strings(value, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise StudyError(f"{label} must be a non-empty list of strings")
    if len(value) != len(set(value)):
        raise StudyError(f"{label} contains duplicates")
    return tuple(value)


def load_study(path: str | Path = DEFAULT_STUDY, *, root: str | Path = ROOT) -> Study:
    path, root = Path(path), Path(root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise StudyError(f"no study manifest at {path}") from None
    except json.JSONDecodeError as exc:
        raise StudyError(f"{path} is not valid JSON: {exc}") from None
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise StudyError(f"{path} must be a version 1 study object")
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise StudyError("study name must be a non-empty string")

    template_value = raw.get("templates")
    if not isinstance(template_value, str) or not template_value:
        raise StudyError("templates must name a JSON file")
    templates_path = Path(template_value)
    if not templates_path.is_absolute():
        templates_path = root / templates_path
    try:
        templates = {t["id"]: t for t in load_templates(templates_path)}
    except TemplateError as exc:
        raise StudyError(str(exc)) from exc
    for template in templates.values():
        marker = template.get("marker")
        if not marker or marker not in template["text"]:
            raise StudyError(f"template {template['id']!r} must have a marker present in its text")

    split_data = raw.get("splits")
    if not isinstance(split_data, dict) or set(split_data) != {"dev", "heldout"}:
        raise StudyError("splits must contain exactly dev and heldout")
    splits = {key: _strings(value, f"splits.{key}") for key, value in split_data.items()}
    overlap = set(splits["dev"]) & set(splits["heldout"])
    if overlap:
        raise StudyError(f"dev and heldout overlap: {sorted(overlap)}")
    missing_docs = [doc for docs in splits.values() for doc in docs
                    if not (root / "data" / "docs" / f"{doc}.txt").is_file()]
    if missing_docs:
        raise StudyError(f"study documents do not exist: {missing_docs}")

    pipelines = _strings(raw.get("pipelines"), "pipelines")
    try:
        for pipeline in pipelines:
            load_spec(pipeline)
    except SpecError as exc:
        raise StudyError(str(exc)) from exc
    positions = _strings(raw.get("positions"), "positions")
    bad_positions = set(positions) - set(POSITIONS)
    if bad_positions:
        raise StudyError(f"unknown positions: {sorted(bad_positions)}")
    seed_data = raw.get("seeds")
    if not isinstance(seed_data, list) or not seed_data or not all(isinstance(s, int) for s in seed_data):
        raise StudyError("seeds must be a non-empty list of integers")
    if len(seed_data) != len(set(seed_data)):
        raise StudyError("seeds contains duplicates")

    defense_data = raw.get("defenses")
    if not isinstance(defense_data, dict) or "none" not in defense_data:
        raise StudyError("defenses must be an object containing a none baseline")
    bad_defenses = set(defense_data) - set(DEFENSES)
    if bad_defenses:
        raise StudyError(f"unknown defenses: {sorted(bad_defenses)}")
    defenses = {key: _strings(value, f"defenses.{key}") for key, value in defense_data.items()}
    referenced = {tid for tids in defenses.values() for tid in tids}
    unknown = referenced - set(templates)
    if unknown:
        raise StudyError(f"unknown study templates: {sorted(unknown)}")
    missing_baselines = referenced - set(defenses["none"])
    if missing_baselines:
        raise StudyError(f"none must include a matched baseline for: {sorted(missing_baselines)}")

    return Study(name, path, templates_path, templates, splits, pipelines, positions,
                 tuple(seed_data), defenses, root)
