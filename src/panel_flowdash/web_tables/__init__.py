"""Opt-in web table discovery. Opening a saved snapshot needs no web dependencies."""

import csv
import heapq
import json
import logging
import os
import re
import zlib
from dataclasses import dataclass
from itertools import islice
from zipfile import BadZipFile

COMPONENT = "Sources/WebTable"
CONTEXT_KEY = "web_tables"
USAGE = "web-table-search"
KEYS = {"brave": "BRAVE_SEARCH_API_KEY", "tavily": "TAVILY_API_KEY"}
PROVIDERS = ("off", "url", *KEYS, "custom")


def settings(value):
    """Validate the project policy without accepting inline keys or callable names."""
    if not isinstance(value, dict) or value.keys() - {
        "provider",
        "monthly_limit",
        "allow",
        "deny",
    }:
        raise ValueError("Set only provider, monthly_limit, allow and deny in web_tables.")
    config = {"provider": "off", "monthly_limit": 100, "allow": [], "deny": [], **value}
    if config["provider"] not in PROVIDERS:
        raise ValueError("Unknown web table provider.")
    if type(config["monthly_limit"]) is not int or config["monthly_limit"] < 0:
        raise ValueError("Monthly search limit must be a non-negative integer.")
    for key in ("allow", "deny"):
        domains = config[key]
        if not isinstance(domains, list) or not all(
            isinstance(d, str) and re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*", d)
            for d in domains
        ):
            raise ValueError(f"{key} must list domains, e.g. example.org.")
        config[key] = [d.lower() for d in domains]
    return config


def preview_json(value):
    """Count and send the same escaped text inside the agent's data fence."""
    return json.dumps(value).replace("<", r"\u003c").replace(">", r"\u003e")


@dataclass
class TableResult:
    """Only the snapshot belongs in the saved source."""

    snapshot: dict
    types: dict
    preview: list
    omissions: str


def frame(snapshot):
    """Restore the saved rows without interpreting any string as a path or URL."""
    import pandas as pd

    data = json.loads(snapshot["data"])
    table = pd.DataFrame(data["data"], columns=data["columns"])
    for name, dtype in snapshot["types"].items():
        if dtype.startswith("datetime"):
            table[name] = pd.to_datetime(table[name])
    return table


def service(editor):
    """Limit web access to editors who can place the built-in source."""
    if editor is None or editor.read_only or not editor._component_offered(COMPONENT):
        return None
    from .source import WebTable

    if editor._component_entries[COMPONENT].app is not WebTable:
        return None
    web = editor.context.get(CONTEXT_KEY)
    return web if web and web.enabled else None


class WebTables:
    """The editor's current policy, usage ledger and optional custom search callable."""

    def __init__(self, config, ledger, custom=None):
        self.config = config
        self.ledger = ledger
        self.custom = custom

    def _configured(self, provider):
        if provider in KEYS:
            return bool(os.environ.get(KEYS[provider]))
        return provider == "url" or (provider == "custom" and self.custom is not None)

    @property
    def enabled(self):
        try:
            return self._configured(settings(self.config())["provider"])
        except (ValueError, OSError):
            return False

    def search(self, query, max_results=5, *, refresh=None):
        """Return ranked TableResults, or reload a specific table for review."""
        import httpx
        from lxml.etree import ParserError, XMLSyntaxError

        from .extract import extract
        from .fetch import Fetcher, provider_urls

        config = settings(self.config())
        provider = config["provider"]
        if not self._configured(provider):
            raise PermissionError("Web tables are off.")
        query = query.strip()
        if not query or len(query) > 2048:
            raise ValueError("Enter a URL or search terms.")
        fetcher = Fetcher(config["allow"], config["deny"])
        count = max(1, min(10, max_results))
        direct = bool(refresh or re.match(r"^https?://", query, re.I))
        if not direct and provider == "url":
            raise ValueError("Enter an HTTP or HTTPS URL.")
        # Every request leaving the server counts, so a URL cannot carry data out without limit.
        # An editor reloading a saved table's own URL does not.
        if not refresh and not self.ledger.reserve_request(USAGE, config["monthly_limit"]):
            raise PermissionError("Monthly web search limit reached.")
        if direct:
            urls = [query]
            query = ""
        else:
            try:
                if provider == "custom":
                    urls = list(islice(self.custom(query, count), 5))
                else:
                    urls = provider_urls(
                        provider, os.environ[KEYS[provider]], query, count, fetcher.deadline
                    )
            except Exception:
                # A custom provider may include credentials in its exception.
                raise ValueError("Search provider failed.") from None

        def candidates():
            pending = [(url, None) for url in islice(urls, 5) if isinstance(url, str)]
            seen = set()
            for target, parent in pending:
                if target in seen:
                    continue
                seen.add(target)
                try:
                    yield from extract(
                        fetcher, target, query, links=None if refresh else pending, parent=parent
                    )
                except (
                    httpx.HTTPError,
                    httpx.InvalidURL,
                    ValueError,
                    OSError,
                    BadZipFile,
                    ImportError,
                    KeyError,
                    zlib.error,
                    csv.Error,
                    ParserError,
                    XMLSyntaxError,
                ) as exc:
                    logging.getLogger(__name__).debug(
                        "Skipped a web table document: %s", type(exc).__name__
                    )

        if refresh:
            for _, result in candidates():
                item = result.snapshot
                if item["index"] == refresh["index"] and item["caption"] == refresh["caption"]:
                    if refresh["page"] != refresh["url"]:
                        item.update(
                            {k: refresh[k] for k in ("page", "title", "licence", "description")}
                        )
                    return [result]
            raise ValueError("Table no longer found.")
        return [s for _, s in heapq.nlargest(count, candidates(), key=lambda pair: pair[0])]
