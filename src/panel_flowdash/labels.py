"""Words that labels keep upper case, shared by the inspector and templates."""

from __future__ import annotations

ACRONYMS = frozenset(
    {
        "api", "co2", "cpu", "csv", "eur", "gbp", "gdp", "gpu", "html", "id", "ip",
        "json", "kpi", "nox", "pm10", "pm25", "roi", "sku", "sql", "ui", "uk", "uri",
        "url", "usa", "usd", "utc", "vat", "xml",
    }
)  # fmt: skip


def acronym_case(words: list[str]) -> list[str]:
    """Return *words* with those in :data:`ACRONYMS` upper case."""
    return [w.upper() if w.lower() in ACRONYMS else w for w in words]
