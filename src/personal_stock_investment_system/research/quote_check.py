"""Deterministic check that report quotes exist in the source text."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace

from personal_stock_investment_system.research.sources import ResearchReport, SourceReference, VerificationIssue

QUOTE_ISSUE_TYPE = "原文引文"
QUOTE_VERIFIED = "已核對"
QUOTE_NOT_FOUND = "原文找不到"

_TIMESTAMP = re.compile(r"\[\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\]")
_ELLIPSIS = re.compile(r"…+|\.{3,}")
_MISSING_QUOTES = {"", "未判定", "未提供", "待補"}


def verify_research_report_quotes(report: ResearchReport) -> ResearchReport:
    """Mark each quote as found or not found; opinions themselves are kept unchanged."""
    source_text = _normalize(report.source.raw_text or report.source.markdown_text)
    if not source_text:
        return report

    issues: dict[tuple[str, str], VerificationIssue] = {}

    def check(items: tuple) -> tuple:
        checked = []
        for item in items:
            reference: SourceReference | None = item.reference
            if reference is None or reference.quote.strip() in _MISSING_QUOTES:
                checked.append(item)
                continue
            found = _quote_exists(reference.quote, source_text)
            reference = replace(reference, quote_status=QUOTE_VERIFIED if found else QUOTE_NOT_FOUND)
            if not found:
                identity = " ".join(value for value in (item.stock, item.company) if value) or "未判定"
                issues.setdefault(
                    (identity, reference.quote),
                    VerificationIssue(
                        item_type=QUOTE_ISSUE_TYPE,
                        target=identity,
                        claim=reference.quote,
                        status="待查證",
                        evidence="這段引文在原文中找不到，請對照原始影片或文件。",
                        reference=reference,
                        confidence="低",
                    ),
                )
            checked.append(replace(item, reference=reference))
        return tuple(checked)

    checked_report = replace(
        report,
        stock_opinions=check(report.stock_opinions),
        stock_relations=check(report.stock_relations),
        company_profiles=check(report.company_profiles),
        technical_notes=check(report.technical_notes),
    )
    return replace(checked_report, verification_issues=report.verification_issues + tuple(issues.values()))


def _quote_exists(quote: str, normalized_source: str) -> bool:
    """Require every part around an ellipsis to appear in order."""
    parts = [part for part in (_normalize(value) for value in _ELLIPSIS.split(quote)) if part]
    position = 0
    for part in parts:
        found_at = normalized_source.find(part, position)
        if found_at < 0:
            return False
        position = found_at + len(part)
    return bool(parts)


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", _TIMESTAMP.sub("", value)).replace("臺", "台").casefold()
    # Keep symbols such as + - % because they can change the meaning of a figure.
    return "".join(
        character
        for character in text
        if character in "+-%" or not (character.isspace() or unicodedata.category(character).startswith(("P", "C")))
    )
