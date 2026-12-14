"""Data model for Suie series / patches."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Check:
    context: str
    state: str = ""
    description: str = ""
    target_url: str = ""

    @classmethod
    def from_any(cls, d: Any) -> "Check":
        if isinstance(d, str):
            return cls(context=d, state="missing")
        return cls(context=d.get("context", "?"), state=d.get("state") or "",
                   description=d.get("description") or "",
                   target_url=d.get("target_url") or "")


@dataclass
class Reviewer:
    name: str
    internal: bool = False
    source: str = ""          # "original" (tag in the posting) or "comment"


@dataclass
class ScoreLine:
    adjustment: float
    comment: str
    emoji: str | None = None


@dataclass
class Patch:
    id: int
    name: str
    author: str | None = None
    delegate: str | None = None
    maintainers: list[str] = field(default_factory=list)
    checks_passing: int = 0
    checks_failed: list[Check] = field(default_factory=list)
    checks_missing: list[Check] = field(default_factory=list)
    reviewers: list[Reviewer] = field(default_factory=list)
    commenters: list[str] = field(default_factory=list)
    score: float = 0.0
    score_lines: list[ScoreLine] = field(default_factory=list)
    raw: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(cls, d: dict) -> "Patch":
        return cls(
            id=d["id"], name=d.get("name") or "", author=d.get("author"),
            delegate=d.get("delegate"), maintainers=list(d.get("maintainers") or []),
            checks_passing=d.get("checks_passing") or 0,
            checks_failed=[Check.from_any(c) for c in d.get("checks_failed") or []],
            checks_missing=[Check.from_any(c) for c in d.get("checks_missing") or []],
            reviewers=[Reviewer(r.get("name", "?"), bool(r.get("internal")), r.get("source") or "")
                       for r in d.get("reviewers") or []],
            commenters=list(d.get("commenters") or []),
            score=d.get("score") or 0.0,
            score_lines=[ScoreLine(s.get("adjustment") or 0, s.get("comment") or "", s.get("emoji"))
                         for s in d.get("score_lines") or []],
            raw=d,
        )

    @property
    def acks(self) -> list[Reviewer]:
        return [r for r in self.reviewers if r.source == "original"]


KNOWN_SERIES_KEYS = {
    "age_total_hours", "age_weekday_hours", "age_weekend_hours", "author", "author_company",
    "checks_summary", "commenters", "date", "delegates", "id", "idle_hours", "is_inactive",
    "lore_url", "machine_score_zero_at", "msgid", "needs_ack", "patches", "patchwork_url",
    "prev_versions", "reviewers_full_comment", "reviewers_full_original", "reviewers_partial",
    "score", "score_lines", "state", "title", "tree_designation", "version",
}


@dataclass
class Series:
    id: int
    title: str
    author: str | None = None
    author_company: str | None = None
    version: int | None = None
    date: str = ""
    msgid: str = ""
    lore_url: str = ""
    patchwork_url: str = ""
    state: str | None = None
    tree: str | None = None
    delegates: list[str] = field(default_factory=list)
    is_inactive: bool = False
    needs_ack: bool = False
    score: float = 0.0
    score_lines: list[ScoreLine] = field(default_factory=list)
    age_total_hours: float = 0.0
    age_weekday_hours: float = 0.0
    age_weekend_hours: float = 0.0
    idle_hours: float = 0.0
    machine_score_zero_at: str | None = None
    checks_summary: dict = field(default_factory=dict)
    reviewers_full_original: list[str] = field(default_factory=list)
    reviewers_full_comment: list[str] = field(default_factory=list)
    reviewers_partial: list[str] = field(default_factory=list)
    commenters: list[str] = field(default_factory=list)
    prev_versions: list[dict] = field(default_factory=list)
    patches: list[Patch] = field(default_factory=list)
    raw: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_json(cls, d: dict) -> "Series":
        return cls(
            id=d["id"], title=d.get("title") or "", author=d.get("author"),
            author_company=d.get("author_company"), version=d.get("version"),
            date=d.get("date") or "", msgid=d.get("msgid") or "",
            lore_url=d.get("lore_url") or "", patchwork_url=d.get("patchwork_url") or "",
            state=d.get("state"), tree=d.get("tree_designation"),
            delegates=list(d.get("delegates") or []),
            is_inactive=bool(d.get("is_inactive")), needs_ack=bool(d.get("needs_ack")),
            score=d.get("score") or 0.0,
            score_lines=[ScoreLine(s.get("adjustment") or 0, s.get("comment") or "", s.get("emoji"))
                         for s in d.get("score_lines") or []],
            age_total_hours=d.get("age_total_hours") or 0.0,
            age_weekday_hours=d.get("age_weekday_hours") or 0.0,
            age_weekend_hours=d.get("age_weekend_hours") or 0.0,
            idle_hours=d.get("idle_hours") or 0.0,
            machine_score_zero_at=d.get("machine_score_zero_at"),
            checks_summary=dict(d.get("checks_summary") or {}),
            reviewers_full_original=list(d.get("reviewers_full_original") or []),
            reviewers_full_comment=list(d.get("reviewers_full_comment") or []),
            reviewers_partial=list(d.get("reviewers_partial") or []),
            commenters=list(d.get("commenters") or []),
            prev_versions=list(d.get("prev_versions") or []),
            patches=[Patch.from_json(p) for p in d.get("patches") or []],
            raw=d,
        )

    def other_fields(self) -> dict:
        return {k: v for k, v in self.raw.items() if k not in KNOWN_SERIES_KEYS}

    @property
    def n_failed(self) -> int:
        return len(self.checks_summary.get("failed") or [])

    @property
    def n_warning(self) -> int:
        return len(self.checks_summary.get("warning") or [])

    @property
    def n_missing(self) -> int:
        return len(self.checks_summary.get("missing") or [])

    @property
    def n_pending(self) -> int:
        return len(self.checks_summary.get("pending") or [])

    @property
    def n_passing(self) -> int:
        return int(self.checks_summary.get("passing") or 0)

    def checks_badge(self) -> str:
        parts = [f"✓{self.n_passing}"]
        if self.n_failed:
            parts.append(f"✗{self.n_failed}")
        if self.n_warning:
            parts.append(f"⚠{self.n_warning}")
        if self.n_pending:
            parts.append(f"…{self.n_pending}")
        if self.n_missing:
            parts.append(f"?{self.n_missing}")
        return " ".join(parts)

    @property
    def n_reviews(self) -> int:
        return len(self.reviewers_full_original) + len(self.reviewers_full_comment)


def fmt_hours(h: float | None) -> str:
    if h is None:
        return "-"
    h = int(h)
    d, h = divmod(h, 24)
    return f"{d}d{h:02d}h" if d else f"{h}h"
