"""Use explicit document references to break close hybrid-search rankings."""

import re
from datetime import date
from typing import Iterable, Mapping
from unicodedata import normalize

from models.catalog_model import normalize_turkish


_DATE = re.compile(
    r"(?<![a-z0-9])(?:(\d{4})-(\d{1,2})-(\d{1,2})|"
    r"(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2}))(?![a-z0-9])"
)
_IDENTIFIER = re.compile(r"(?<![\w-])(?<!\d[.,])(?:[a-z]{2,8}\d{7,}|\d{7,})(?![\w-]|[.,]\d)")
_PROJECT_CODE = re.compile(r"(?<![\w-])[a-z][a-z0-9]{1,7}[-_]\d{2,8}(?:[-_][a-z0-9]{1,8})*(?![\w-])")
_NUMBERED_REFERENCE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*/\s*(\d{2,5})(?!\d)")
_NUMBERED_LABEL = re.compile(
    r"(?<![a-z0-9])(\d{1,3})\.?\s*(donem(?:i(?:nde|nden|ne|nin)?)?|revizyon|rev)(?![a-z0-9])"
    r"|(?<![a-z0-9])(revizyon|rev)\s*[.:-]?\s*(\d{1,3})(?![a-z0-9])"
)
_FILE_EXTENSION = re.compile(r"\.(?:pdf|docx?|xlsx?|xlsm|csv|txt|pptx?)$", re.IGNORECASE)


def _dates(text: str) -> set[date]:
    dates = set()
    for iso_year, iso_month, iso_day, day, month, year in _DATE.findall(text):
        day, month, year = (iso_day, iso_month, iso_year) if iso_year else (day, month, year)
        try:
            dates.add(date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day)))
        except ValueError:
            continue
    return dates


def _numbered_labels(text: str) -> set[tuple[str, int]]:
    return {("donem" if after.startswith("donem") else "revizyon", int(left or right))
            for left, after, _, right in _NUMBERED_LABEL.findall(text)}


def _project_codes(text: str) -> set[str]:
    codes = {code.replace('_', '-') for code in _PROJECT_CODE.findall(text)}
    # An underscore may also separate a filename prefix/suffix from a hyphenated code.
    if "_" in text and "-" in text:
        codes.update(_PROJECT_CODE.findall(text.replace("_", " ")))
    return codes


def document_reference_boosts(
    query: str,
    documents: Mapping[int, tuple[str, Iterable[str]]],
) -> dict[int, float]:
    """Give each document one bounded bonus, regardless of how many chunks matched."""
    normalized = normalize_turkish(normalize('NFC', query))
    identifiers = set(_IDENTIFIER.findall(normalized))
    project_codes = _project_codes(normalized)
    references = {year + number for year, number in _NUMBERED_REFERENCE.findall(normalized)}
    dates = _dates(normalized)
    labels = _numbered_labels(normalized)
    mentioned_names = []
    filenames = {doc_id: normalize_turkish(normalize('NFC', name)) for doc_id, (name, _) in documents.items()}
    for doc_id, name in filenames.items():
        if _FILE_EXTENSION.search(name):
            name_pattern = r"\s+".join(re.escape(part) for part in name.split())
            for match in re.finditer(rf"(?<![\w.-]){name_pattern}(?![\w-])", normalized):
                mentioned_names.append((doc_id, match.start(), match.end()))

    explicit_docs = {doc_id for doc_id, start, end in mentioned_names
                     if not any(left <= start and end <= right and (left, right) != (start, end)
                                for _, left, right in mentioned_names)}
    boosts = {doc_id: 0.007 for doc_id in explicit_docs}
    if not (identifiers or references or dates or labels or project_codes):
        return boosts

    for doc_id, (_, excerpts) in documents.items():
        if doc_id in explicit_docs:
            continue
        name = filenames[doc_id]
        body = normalize_turkish(normalize('NFC', "\n".join(excerpts)))
        name_ids = set(_IDENTIFIER.findall(_FILE_EXTENSION.sub("", name)))
        body_ids = set(_IDENTIFIER.findall(body))
        body_refs = {year + number for year, number in _NUMBERED_REFERENCE.findall(body)}

        score = 0.0
        if (identifiers & (name_ids | body_ids) or references & (name_ids | body_refs)
                or project_codes & (_project_codes(name) | _project_codes(body))):
            score += 0.0028
        if dates:
            filename_dates = dates & _dates(name)
            body_dates = dates & _dates(body)
            score += (0.0018 * len(filename_dates) + 0.0012 * len(body_dates - filename_dates)) / len(dates)
        if labels & _numbered_labels(name):
            score += 0.0018
        if score:
            boosts[doc_id] = min(score, 0.005)
    return boosts
