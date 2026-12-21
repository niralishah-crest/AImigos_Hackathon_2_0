"""Parse markdown release-note tables: | Version | Date | Change History |."""

import re
from dataclasses import dataclass
from datetime import date

_ROW = re.compile(r"^\|\s*(?P<version>\d+(?:\.\d+)+)\s*\|\s*(?P<date>[^|]*)\|\s*(?P<notes>.*?)\s*\|?\s*$")
_DATE_FORMATS = [
    (re.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})$"), ("day", "month", "year")),
    (re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$"), ("year", "month", "day")),
    (re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$"), ("day", "month", "year")),
]


@dataclass(frozen=True)
class ReleaseRow:
    version: str
    release_date: str | None
    notes: str
    line: int


def parse_date(value: str) -> str | None:
    value = value.strip()
    for pattern, order in _DATE_FORMATS:
        match = pattern.match(value)
        if not match:
            continue
        parts = dict(zip(order, (int(group) for group in match.groups()), strict=True))
        try:
            return date(parts["year"], parts["month"], parts["day"]).isoformat()
        except ValueError:
            return None
    return None


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def parse_release_table(markdown: str) -> list[ReleaseRow]:
    """Rows sorted oldest first (by version)."""
    rows = []
    for line_number, line in enumerate(markdown.splitlines(), start=1):
        match = _ROW.match(line.strip())
        if not match:
            continue
        notes = re.sub(r"<br\s*/?>", " ", match.group("notes"), flags=re.IGNORECASE)
        rows.append(
            ReleaseRow(match.group("version"), parse_date(match.group("date")), notes.strip(), line_number)
        )
    return sorted(rows, key=lambda row: version_key(row.version))
