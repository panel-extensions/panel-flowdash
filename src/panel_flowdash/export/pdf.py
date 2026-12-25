"""The PDF writer: the HTML writer's page printed by WeasyPrint, or by Chromium through Playwright."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading

from panel_flowdash._threads import import_without_extensions
from panel_flowdash.export.build import ExportUnavailable
from panel_flowdash.export.document import ExportDocument
from panel_flowdash.export.html import write_html

ENGINES = ("weasyprint", "chromium")

UNAVAILABLE = (
    "PDF export needs WeasyPrint (pip install 'panel-flowdash[pdf]') or Playwright with "
    "Chromium (pip install playwright, then playwright install chromium)."
)
BUSY = "Other PDF exports are running; try again in a minute."
TOO_SLOW = "The PDF took too long to print."

#: PDF exports printed at once in this process; each lays out the whole report or runs a
#: browser, so many at once would exhaust the server's memory.
MAX_CONCURRENT = 2
#: Seconds an export waits for one of those slots, and Chromium may take to start, and
#: then to load and print the page.
SLOT_TIMEOUT = 30
RENDER_TIMEOUT = 60

_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT)


def _weasyprint(page: str) -> bytes:
    weasyprint = import_without_extensions("weasyprint", ("lxml",))

    # The page embeds its images as data URLs; anything else, a file or a site, is not read.
    if hasattr(weasyprint, "URLFetcher"):
        fetcher = weasyprint.URLFetcher(allowed_protocols=["data"], allow_redirects=False)
    else:

        def fetcher(url, *args, **kwargs):
            if url.startswith("data:"):
                return weasyprint.default_url_fetcher(url, *args, **kwargs)
            raise ValueError(f"Exports fetch no URLs: {url[:80]}")

    return weasyprint.HTML(string=page, url_fetcher=fetcher).write_pdf()


def _chromium(page: str) -> bytes:
    from playwright.async_api import async_playwright

    async def render(browser) -> bytes:
        context = await browser.new_context(java_script_enabled=False, offline=True)
        tab = await context.new_page()
        await tab.set_content(page, wait_until="load")
        return await tab.pdf(format="A4", print_background=True, prefer_css_page_size=True)

    async def run() -> bytes:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(timeout=RENDER_TIMEOUT * 1000)
            try:
                # Playwright gives printing no timeout, so the whole render has one; closing
                # the browser then ends the print and frees the export's slot.
                return await asyncio.wait_for(render(browser), RENDER_TIMEOUT)
            except TimeoutError:
                raise ExportUnavailable(TOO_SLOW) from None
            finally:
                await browser.close()

    # A server's thread already runs an event loop, so the render gets a thread of its own.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, run()).result()


def available_engine() -> str | None:
    """Return the PDF engine that can run here, WeasyPrint first, or None."""
    try:
        import_without_extensions("weasyprint", ("lxml",))

        return "weasyprint"
    except Exception:
        pass
    try:
        import playwright.sync_api  # noqa: F401

        return "chromium"
    except ImportError:
        return None


def write_pdf(document: ExportDocument, engine: str | None = None) -> bytes:
    """Return *document* as a PDF, printed from its HTML with *engine*, by default the first available."""
    engine = engine or available_engine()
    if engine not in ENGINES:
        raise ExportUnavailable(UNAVAILABLE)
    page = write_html(document)
    if not _SLOTS.acquire(timeout=SLOT_TIMEOUT):
        raise ExportUnavailable(BUSY)
    try:
        return _weasyprint(page) if engine == "weasyprint" else _chromium(page)
    except ImportError:
        raise ExportUnavailable(UNAVAILABLE) from None
    except Exception as exc:
        if engine == "chromium" and "Executable doesn't exist" in str(exc):
            raise ExportUnavailable(UNAVAILABLE) from None
        raise
    finally:
        _SLOTS.release()
