"""Shared base for optional views whose pane lets people explore and rearrange the data.

Perspective and GraphicWalker keep their state in the browser. Anyone who can see
the dashboard may explore in them; an editor saves what they built into the
node's ``spec`` with the view's *Save view* button, and only keys on the view's
allowlist are kept.
"""

from __future__ import annotations

import copy
import json
import logging
import typing as t
import weakref

import narwhals as nw
import panel as pn
import param

from panel_flowdash.queryable import Queryable
from panel_flowdash.views.base import SpecView

logger = logging.getLogger("panel_flowdash")


def _json_safe(value: t.Any, what: str) -> t.Any:
    """Return *value* as plain JSON data, or raise ValueError naming *what*."""
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what} must be plain JSON data: {exc}") from None


class ExplorerView(SpecView):
    """A spec view over a browser-side explorer whose state editors can save to ``spec``."""

    __abstract = True

    requires_spec = False

    #: Keys a saved spec may set; anything else is refused.
    allowed_keys: t.ClassVar[frozenset[str]] = frozenset()
    #: Keys that describe what the pane shows; a save replaces them all, so removing one clears it.
    state_keys: t.ClassVar[frozenset[str]] = frozenset()
    #: The name used in messages about the spec.
    spec_name: t.ClassVar[str] = "view"

    def __init__(self, **params: t.Any) -> None:
        self._pane: t.Any = None
        self._saved_key: tuple | None = None
        self._dark: bool | None = None
        super().__init__(**params)

    @classmethod
    def check_spec(cls, spec: dict[str, t.Any], columns: list[str]) -> dict[str, t.Any]:
        unknown = sorted(set(spec) - cls.allowed_keys)
        if unknown:
            raise ValueError(
                f"The {cls.spec_name} spec may not set {', '.join(unknown)}; "
                f"allowed keys are {', '.join(sorted(cls.allowed_keys))}."
            )
        return _json_safe(dict(spec), f"The {cls.spec_name} spec")

    def _shows_spec(self) -> bool:
        return (
            self._saved_key is not None
            and self._rendered is not None
            and self._saved_key == self._render_key()
        )

    def _can_save(self) -> bool:
        editor = self.editor
        return bool(
            editor is not None
            and getattr(editor, "editable", False)
            and not getattr(editor, "read_only", True)
            and not getattr(editor, "preview", True)
        )

    def _make_pane(self, spec: dict[str, t.Any], frame: t.Any, dark: bool) -> t.Any:
        """Return the explorer pane for *spec* over the pandas *frame*."""
        raise NotImplementedError

    def _apply_theme(self, pane: t.Any, dark: bool) -> None:
        """Switch *pane* between its light and dark look."""
        raise NotImplementedError

    async def _pane_state(self) -> dict[str, t.Any]:
        """Return the spec keys describing what the pane on screen shows."""
        raise NotImplementedError

    def _build_pane(
        self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any], queryable: Queryable
    ) -> t.Any:
        self._saved_key = None
        dark = self._dark if self._dark is not None else pn.config.theme == "dark"
        pane = self._make_pane(spec, frame.to_pandas(), dark)
        self._pane = pane
        objects = [pane]
        editor = self.editor
        if editor is not None:
            save = pn.ui.Button(
                label="Save view",
                icon="save",
                variant="outlined",
                size="small",
                align="end",
                css_classes=["fd-save-view"],
                description=f"Save this {self.spec_name} layout with the dashboard",
                visible=pn.bind(
                    lambda editable, read_only, preview: (
                        editable and not read_only and not preview
                    ),
                    editor.param.editable,
                    editor.param.read_only,
                    editor.param.preview,
                ),
            )
            save.on_click(self._on_save)
            objects.insert(0, save)
        wrapper = pn.ui.Column(*objects, sizing_mode="stretch_both", margin=0)
        view = weakref.ref(self)

        def follow(event: t.Any) -> None:
            if (node := view()) is not None:
                node._follow_theme(bool(event.new))

        wrapper.param.watch(follow, "dark_theme")
        if self._dark is None and bool(wrapper.dark_theme) != dark:
            self._follow_theme(bool(wrapper.dark_theme))
        return wrapper

    @param.depends("_rendered", watch=True)
    def _drop_pane(self) -> None:
        if self._rendered is None:
            self._pane = None

    def _follow_theme(self, dark: bool) -> None:
        self._dark = dark
        if self._pane is not None:
            self._apply_theme(self._pane, dark)

    async def _on_save(self, _event: t.Any = None) -> None:
        try:
            await self.save_view()
        except TimeoutError:
            message = f"The {self.spec_name} view did not respond in time; nothing was saved."
            if self.editor is not None:
                self.editor.notify("warning", message)
            else:
                logger.warning(message)

    def _may_save(self, pane: t.Any) -> bool:
        return (
            pane is not None
            and self._pane is pane
            and self._rendered is not None
            and (self.editor is None or self._can_save())
        )

    async def save_view(self) -> bool:
        """Save what the pane on screen shows to ``spec``; False for people who may not edit."""
        pane = self._pane
        if not self._may_save(pane):
            return False
        state = await self._pane_state()
        # The pane may have been rebuilt, or edit rights withdrawn, while it reported.
        if not self._may_save(pane):
            return False
        kept = self.allowed_keys - self.state_keys
        spec = {k: v for k, v in (self.spec or {}).items() if k in kept}
        spec.update({k: v for k, v in state.items() if k in self.allowed_keys})
        spec = self.check_spec(spec, [])
        key = list(self._render_key())
        key[1] = copy.deepcopy(spec)
        self._saved_key = tuple(key)
        self.spec = spec
        return True


__all__ = ["ExplorerView"]
