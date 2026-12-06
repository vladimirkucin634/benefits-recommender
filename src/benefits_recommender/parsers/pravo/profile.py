"""Discovery profile loading and candidate scoring."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml


@dataclass(frozen=True)
class Jurisdiction:
    name: str
    level: str
    source: str
    enabled: bool
    blocks: Tuple[str, ...]
    categories: Tuple[str, ...]
    authority_name_patterns: Tuple[str, ...]
    source_url: Optional[str]
    note: Optional[str]


@dataclass(frozen=True)
class DiscoveryProfile:
    name: str
    min_score: int
    benefit_phrases: Tuple[str, ...]
    recipient_phrases: Tuple[str, ...]
    negative_phrases: Tuple[str, ...]
    amendment_phrases: Tuple[str, ...]
    jurisdictions: Tuple[Jurisdiction, ...]


class ProfileError(ValueError):
    """Raised when a discovery profile is missing or malformed."""


def default_profile_path() -> Path:
    return Path(
        str(files("benefits_recommender.parsers.pravo") / "profiles/moscow.yaml")
    )


def _strings(value: Any, field: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ProfileError(f"{field} must be a list of strings")
    return tuple(value)


def load_profile(path: Optional[Path] = None) -> DiscoveryProfile:
    profile_path = path or default_profile_path()
    try:
        raw = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProfileError(f"cannot load profile {profile_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProfileError("profile root must be a mapping")

    rules = raw.get("rules")
    jurisdiction_values = raw.get("jurisdictions")
    if not isinstance(rules, dict) or not isinstance(jurisdiction_values, dict):
        raise ProfileError("profile must contain rules and jurisdictions mappings")

    jurisdictions: List[Jurisdiction] = []
    for name, value in jurisdiction_values.items():
        if not isinstance(name, str) or not isinstance(value, dict):
            raise ProfileError("each jurisdiction must be a named mapping")
        query = value.get("query") or {}
        if not isinstance(query, dict):
            raise ProfileError(f"jurisdictions.{name}.query must be a mapping")
        jurisdictions.append(
            Jurisdiction(
                name=name,
                level=str(value.get("level") or ""),
                source=str(value.get("source") or ""),
                enabled=bool(value.get("enabled", True)),
                blocks=_strings(query.get("blocks"), f"{name}.query.blocks"),
                categories=_strings(
                    query.get("categories"), f"{name}.query.categories"
                ),
                authority_name_patterns=_strings(
                    query.get("authority_name_patterns"),
                    f"{name}.query.authority_name_patterns",
                ),
                source_url=(
                    str(value["source_url"]) if value.get("source_url") else None
                ),
                note=str(value["note"]) if value.get("note") else None,
            )
        )

    try:
        name = str(raw["name"])
        min_score = int(raw.get("min_score", 5))
    except (KeyError, TypeError, ValueError) as exc:
        raise ProfileError("profile name/min_score is invalid") from exc

    return DiscoveryProfile(
        name=name,
        min_score=min_score,
        benefit_phrases=_strings(rules.get("benefit_phrases"), "benefit_phrases"),
        recipient_phrases=_strings(rules.get("recipient_phrases"), "recipient_phrases"),
        negative_phrases=_strings(rules.get("negative_phrases"), "negative_phrases"),
        amendment_phrases=_strings(rules.get("amendment_phrases"), "amendment_phrases"),
        jurisdictions=tuple(jurisdictions),
    )


def score_candidate(
    item: Mapping[str, Any], profile: DiscoveryProfile
) -> Tuple[int, List[Dict[str, Any]]]:
    title = str(item.get("name") or item.get("complexName") or "").casefold()
    score = 0
    reasons: List[Dict[str, Any]] = []

    groups = (
        ("benefit_phrase", profile.benefit_phrases, 5, 10),
        ("recipient_phrase", profile.recipient_phrases, 4, 8),
        ("amendment_phrase", profile.amendment_phrases, 2, 2),
        ("negative_phrase", profile.negative_phrases, -5, -10),
    )
    for reason_type, phrases, points, cap in groups:
        matches = [phrase for phrase in phrases if phrase.casefold() in title]
        if not matches:
            continue
        contribution = points * len(matches)
        contribution = min(contribution, cap) if points > 0 else max(contribution, cap)
        score += contribution
        reasons.extend(
            {"type": reason_type, "phrase": phrase, "points": points}
            for phrase in matches
        )
    return score, reasons
