"""The browser tab's title: the page shown and the app's name, kept current without a reload."""

from __future__ import annotations

import typing as t

# What Panel titles a document when the server was given no title.
PANEL_DEFAULT_TITLE = "Panel Application"

# The app's name when nothing names it, the default of ``FlowDashApp.title``.
APP_TITLE = "FlowDash"

SEPARATOR = " · "


def tab_title(app_name: str, page: t.Sequence[str] = ()) -> str:
    """Return the tab title for the *page* labels, innermost first, within the app *app_name*."""
    labels = [label.strip() for label in page if label and label.strip()]
    return (
        SEPARATOR.join([*labels, app_name.strip()]) if app_name.strip() else SEPARATOR.join(labels)
    )
