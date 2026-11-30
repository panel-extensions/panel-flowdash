"""Follow the browser's colour scheme until the user picks light or dark."""

from __future__ import annotations

import param
from panel.custom import JSComponent

#: The localStorage key under which the browser remembers the user's light or dark pick.
STORAGE_KEY = "flowdash.color_scheme"


class ColorSchemeFollower(JSComponent):
    """Keeps a page's ``dark_theme`` on the browser's ``prefers-color-scheme``.

    Once the user toggles the theme, their pick wins: it is remembered in the
    browser's localStorage and used on later visits, and changes of the
    system scheme are ignored from then on.
    """

    system_dark = param.Boolean(
        default=None, allow_None=True, doc="Whether the browser prefers a dark scheme."
    )

    choice = param.Selector(
        default=None,
        objects=[None, "light", "dark"],
        doc="The scheme the user picked, which wins over the system's.",
    )

    _esm = f"""
    const KEY = "{STORAGE_KEY}"
    export function render({{model}}) {{
      try {{
        const stored = window.localStorage.getItem(KEY)
        if (stored === "light" || stored === "dark") {{ model.choice = stored }}
      }} catch (e) {{}}
      const query = window.matchMedia("(prefers-color-scheme: dark)")
      model.system_dark = query.matches
      const onChange = (event) => {{ model.system_dark = event.matches }}
      query.addEventListener("change", onChange)
      model.on("choice", () => {{
        if (model.choice == null) {{ return }}
        try {{ window.localStorage.setItem(KEY, model.choice) }} catch (e) {{}}
      }})
      model.on("remove", () => query.removeEventListener("change", onChange))
    }}
    """

    def __init__(self, page=None, following=True, **params):
        params.setdefault("height", 0)
        params.setdefault("width", 0)
        params.setdefault("margin", 0)
        params.setdefault("styles", {"display": "none"})
        super().__init__(**params)
        self._page = page
        self._applying = False
        self._following = False
        if page is not None:
            page.param.watch(self._on_page_theme, "dark_theme")
        self.following = following

    @property
    def following(self) -> bool:
        """Whether the page's scheme is kept on the system's or the user's pick."""
        return self._following

    @following.setter
    def following(self, value: bool):
        resumed = bool(value) and self._page is not None and not self._following
        self._following = bool(value) and self._page is not None
        if resumed:
            self._apply()

    @param.depends("system_dark", "choice", watch=True)
    def _apply(self):
        if not self.following:
            return
        dark = self.system_dark if self.choice is None else self.choice == "dark"
        if dark is None or dark == self._page.dark_theme:
            return
        self._applying = True
        try:
            self._page.dark_theme = dark
        finally:
            self._applying = False

    def _on_page_theme(self, event):
        if self._applying or not self.following:
            return
        self.choice = "dark" if event.new else "light"
