"""Agent-submitted feedback: wrong definitions, bad results, missing capability.

An agent working through the API or the MCP surface is the first thing to
notice when a tool description is misleading, a field means something other
than it says, or an index returns something implausible. This is where it says
so, in a form a human can act on later.

**One JSON file per record.** Records are append-only and never edited, so
concurrent submitters cannot clobber each other and a partially-written file
can never corrupt an earlier one. Filenames are derived from the timestamp and
a generated UUID — never from caller input, which must not reach the
filesystem.

Location, in order:

1. ``$FEEDBACK_DIR`` if set,
2. otherwise ``<system temp>/open-pulse-feedback``.

The directory is created on first write. A write failure is reported to the
caller rather than raised — losing a feedback note must never fail the request
that produced it.

Records carry a **reproduction**, because feedback without one is rarely
actionable. :func:`validate_reproduction` enforces that for the kinds where it
matters (see ``REPRO_REQUIRED_KINDS``); a report that cannot be reproduced is
still accepted, but it has to say so explicitly.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_FEEDBACK_DIR = "FEEDBACK_DIR"
_DEFAULT_DIRNAME = "open-pulse-feedback"

#: What the feedback is about. Open set in spirit, but these are the ones the
#: tool descriptions advertise, so they stay greppable.
KINDS = (
    "definition",          # a tool/field/route description is wrong or unclear
    "bug",                 # something returned an error or an impossible result
    "data_quality",        # the data itself looks wrong (stale, duplicated, mis-parsed)
    "missing_capability",  # the surface cannot express what was needed
    "other",
)

SEVERITIES = ("low", "medium", "high")

#: Kinds where "what did you do, what happened, what did you expect" is the
#: whole value of the report.
REPRO_REQUIRED_KINDS = frozenset({"definition", "bug", "data_quality"})

MAX_SUMMARY = 200
MAX_TEXT = 8_000
MAX_LIST_LIMIT = 500

# Filenames are generated, but be explicit that nothing caller-controlled can
# influence them.
_SAFE_STEM = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$")


class FeedbackError(ValueError):
    """The submission is missing something that would make it actionable."""


@dataclass
class Reproduction:
    """How to see the problem again — the part that makes feedback useful."""

    observed: str
    """What actually happened."""
    expected: str
    """What the caller expected instead, and why."""
    steps: list[str] = field(default_factory=list)
    """Ordered actions to reproduce. For a single call, one entry is fine."""
    tool: str | None = None
    """MCP tool or API route involved, e.g. `search_index` / `POST /v2/rete/query`."""
    arguments: dict[str, Any] | None = None
    """Exact arguments used. Copy them verbatim — paraphrase makes it unusable."""

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in (None, [], {})}


@dataclass
class FeedbackRecord:
    """One stored note. Immutable once written."""

    id: str
    created_at: str
    kind: str
    summary: str
    detail: str
    source: str
    severity: str = "medium"
    subject: str | None = None
    reproducible: bool = True
    reproduction: dict[str, Any] | None = None
    reporter: str | None = None
    context: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


def feedback_dir() -> Path:
    """Where records are written. See the module docstring for resolution."""
    override = os.getenv(ENV_FEEDBACK_DIR)
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return Path(tempfile.gettempdir()) / _DEFAULT_DIRNAME


def _clip(value: str | None, limit: int) -> str:
    """Bound caller-supplied text; agents can be verbose and this is on disk."""
    text = (value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def validate_reproduction(
    kind: str,
    reproduction: Reproduction | None,
    *,
    reproducible: bool = True,
) -> None:
    """Reject reports that could not be acted on.

    A `definition`/`bug`/`data_quality` report needs either a reproduction or an
    explicit ``reproducible=False``. Saying "I can't reproduce this" is fine and
    useful; silently omitting it is not.
    """
    if kind not in REPRO_REQUIRED_KINDS or not reproducible:
        return
    if reproduction is None:
        message = (
            f"kind={kind!r} needs a reproduction (observed + expected), or "
            f"reproducible=false if it genuinely cannot be reproduced"
        )
        raise FeedbackError(message)
    if not reproduction.observed.strip() or not reproduction.expected.strip():
        message = (
            "reproduction needs both `observed` (what happened) and `expected` "
            "(what should have happened) — one without the other is not actionable"
        )
        raise FeedbackError(message)


def submit(  # noqa: PLR0913 — one parameter per stored field
    *,
    kind: str,
    summary: str,
    detail: str,
    source: str,
    severity: str = "medium",
    subject: str | None = None,
    reproducible: bool = True,
    reproduction: Reproduction | None = None,
    reporter: str | None = None,
    context: dict[str, Any] | None = None,
    directory: Path | None = None,
) -> FeedbackRecord:
    """Validate and persist one feedback record.

    Raises :class:`FeedbackError` when the submission is not actionable. Any
    *storage* failure is logged and re-raised as :class:`OSError` for the caller
    to translate — the API layer turns it into a 503 rather than losing the
    request.
    """
    if kind not in KINDS:
        message = f"kind must be one of {KINDS}, got {kind!r}"
        raise FeedbackError(message)
    if severity not in SEVERITIES:
        message = f"severity must be one of {SEVERITIES}, got {severity!r}"
        raise FeedbackError(message)
    summary_text = _clip(summary, MAX_SUMMARY)
    if not summary_text:
        message = "summary is required — one line naming the problem"
        raise FeedbackError(message)

    validate_reproduction(kind, reproduction, reproducible=reproducible)

    now = datetime.now(timezone.utc)
    record = FeedbackRecord(
        id=str(uuid.uuid4()),
        created_at=now.isoformat().replace("+00:00", "Z"),
        kind=kind,
        summary=summary_text,
        detail=_clip(detail, MAX_TEXT),
        source=source,
        severity=severity,
        subject=_clip(subject, MAX_SUMMARY) or None,
        reproducible=reproducible,
        reproduction=reproduction.to_dict() if reproduction else None,
        reporter=_clip(reporter, MAX_SUMMARY) or None,
        context=context or None,
    )

    target_dir = directory or feedback_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    # Timestamp-first so a plain directory listing is chronological; uuid tail
    # so two submissions in the same second cannot collide.
    stem = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{record.id.replace('-', '')[:12]}"
    path = target_dir / f"{stem}.json"
    # Write to a sibling temp file and replace, so a reader never sees a
    # half-written record.
    tmp_path = path.with_suffix(".json.part")
    tmp_path.write_text(
        json.dumps(record.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)
    logger.info("feedback: stored %s (%s) at %s", record.id, kind, path)
    return record


def load_all(directory: Path | None = None) -> list[FeedbackRecord]:
    """Every stored record, newest first. Unreadable files are skipped."""
    target_dir = directory or feedback_dir()
    if not target_dir.is_dir():
        return []
    records: list[FeedbackRecord] = []
    for path in sorted(target_dir.glob("*.json"), reverse=True):
        if not _SAFE_STEM.match(path.stem):
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("feedback: skipping unreadable record %s", path)
            continue
        known = set(FeedbackRecord.__dataclass_fields__)
        records.append(FeedbackRecord(**{k: v for k, v in raw.items() if k in known}))
    return records


def query(
    *,
    kind: str | None = None,
    severity: str | None = None,
    subject: str | None = None,
    limit: int = 50,
    directory: Path | None = None,
) -> list[FeedbackRecord]:
    """Filtered view over the stored records, newest first."""
    capped = max(1, min(limit, MAX_LIST_LIMIT))
    out: list[FeedbackRecord] = []
    for record in load_all(directory):
        if kind is not None and record.kind != kind:
            continue
        if severity is not None and record.severity != severity:
            continue
        if subject is not None and (record.subject or "") != subject:
            continue
        out.append(record)
        if len(out) >= capped:
            break
    return out


def get(feedback_id: str, directory: Path | None = None) -> FeedbackRecord | None:
    """One record by id, or None."""
    return next((r for r in load_all(directory) if r.id == feedback_id), None)
