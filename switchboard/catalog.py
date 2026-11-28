"""Load the YAML config (verticals, buyers, A/B arms) into typed objects."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .settings import CONFIG_DIR


@dataclass(frozen=True)
class Question:
    key: str
    ask: str
    type: str                      # bool | int | choice
    options: tuple[str, ...] = ()
    min: int | None = None
    max: int | None = None


@dataclass(frozen=True)
class Vertical:
    id: str
    label: str
    group: str
    caller_phrases: tuple[str, ...]
    questions: tuple[Question, ...]
    disqualify: tuple[dict, ...] = ()

    def question(self, key: str) -> Question | None:
        return next((q for q in self.questions if q.key == key), None)


@dataclass(frozen=True)
class Buyer:
    id: str
    name: str
    vertical: str
    zones: tuple[str, ...]
    bid: float
    daily_cap: int
    billable_seconds: int
    hours: Any                     # "always" or dict
    filters: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Arm:
    key: str
    name: str
    prompt_version: str
    greeting: str
    style: str


@dataclass(frozen=True)
class Catalog:
    verticals: dict[str, Vertical]
    buyers: tuple[Buyer, ...]
    arms: dict[str, Arm]
    experiment: dict
    brand: str
    versions: dict[str, int]
    fingerprint: str               # short hash of all config files: stamped on every call

    def buyers_for(self, vertical: str) -> list[Buyer]:
        return [b for b in self.buyers if b.vertical == vertical]

    def buyer(self, buyer_id: str) -> Buyer | None:
        return next((b for b in self.buyers if b.id == buyer_id), None)


def _clean(text: str) -> str:
    return " ".join(str(text).split())


def load_catalog(config_dir: Path = CONFIG_DIR) -> Catalog:
    paths = {name: config_dir / f"{name}.yaml" for name in ("verticals", "buyers", "variants")}
    raw = {name: yaml.safe_load(p.read_text(encoding="utf-8")) for name, p in paths.items()}

    digest = hashlib.sha256()
    for name in sorted(paths):
        digest.update(paths[name].read_bytes())

    verticals = {}
    for vid, v in raw["verticals"]["verticals"].items():
        qs = tuple(
            Question(
                key=q["key"], ask=q["ask"], type=q["type"],
                options=tuple(q.get("options", ())), min=q.get("min"), max=q.get("max"),
            )
            for q in v["questions"]
        )
        verticals[vid] = Vertical(
            id=vid, label=v["label"], group=v["group"],
            caller_phrases=tuple(v.get("caller_phrases", ())),
            questions=qs, disqualify=tuple(v.get("disqualify", ())),
        )

    buyers = []
    for b in raw["buyers"]["buyers"]:
        if b["vertical"] not in verticals:
            raise ValueError(f"buyer {b['id']} has unknown vertical {b['vertical']}")
        buyers.append(Buyer(
            id=b["id"], name=b["name"], vertical=b["vertical"], zones=tuple(b["zones"]),
            bid=float(b["bid"]), daily_cap=int(b["daily_cap"]),
            billable_seconds=int(b["billable_seconds"]), hours=b["hours"],
            filters=b.get("filters") or {},
        ))

    arms = {
        key: Arm(key=key, name=a["name"], prompt_version=a["prompt_version"],
                 greeting=_clean(a["greeting"]), style=_clean(a["style"]))
        for key, a in raw["variants"]["arms"].items()
    }
    return Catalog(
        verticals=verticals,
        buyers=tuple(buyers),
        arms=arms,
        experiment=raw["variants"]["experiment"],
        brand=raw["variants"].get("brand", "Kestrel Connect"),
        versions={name: int(raw[name].get("version", 0)) for name in raw},
        fingerprint=digest.hexdigest()[:10],
    )


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    return load_catalog()
