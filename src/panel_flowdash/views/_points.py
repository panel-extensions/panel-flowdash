"""Resident columns and selection overlays for DeckGL's DatashaderLayer."""

from __future__ import annotations

import base64
import math
import os
from dataclasses import replace
from functools import lru_cache, reduce
from operator import and_
from pathlib import Path

import numpy as np
import pandas as pd
import panel as pn

from panel_flowdash.geometry import Box, Circle, simplify_lasso
from panel_flowdash.queryable import NarwhalsQueryable, Predicate, _unwrap_scalar, queryable_frame
from panel_flowdash.selection import Selection, from_geometry

# Leave room for the rest of the document in Panel's initial WebSocket message.
_CLIENT_BYTES = 16 << 20
_COLUMN_BYTES = 4 << 30
_COLORS = (
    "#38bdf8",
    "#fb923c",
    "#4ade80",
    "#e879f9",
    "#facc15",
    "#f87171",
    "#2dd4bf",
    "#a78bfa",
    "#f472b6",
    "#a3e635",
    "#818cf8",
    "#fcd34d",
)


def _module_url(source: bytes) -> str:
    return "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")


@lru_cache(maxsize=1)
def _layer_module(bundle: str) -> str:
    # Only the host chooses executable code, never a saved dashboard or a layer spec.
    if not bundle:
        raise ValueError(
            "Set FLOWDASH_DATASHADER_BUNDLE to datashader-js's datashader-deckgl-wasm.min.mjs."
        )
    url = _module_url(Path(bundle).read_bytes())
    adapter = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
    return _module_url(adapter.replace("datashader-js/deckgl", url).encode())


def _mercator(lon, lat):
    radius = 6378137.0
    return (
        np.radians(lon) * radius,
        np.log(np.tan(np.radians(90 + np.clip(lat, -85.051129, 85.051129)) / 2)) * radius,
    )


def _range_tests(p):
    lo, hi = p.values
    if lo is not None:
        yield {
            "where": p.field,
            "op": "ge" if p.closed in ("both", "left") else "gt",
            "args": [lo],
        }
    if hi is not None:
        yield {
            "where": p.field,
            "op": "le" if p.closed in ("both", "right") else "lt",
            "args": [hi],
        }


class PointData:
    """Keep the spatial index in source units so a lasso means the same thing in SQL."""

    def __init__(self, frame, position, layer):
        import datashader_rs as ds

        self.position = position
        self.key = layer.get("key")
        self.category = layer.get("category")
        self.frame = frame
        self.columns = {}
        self.labels = {}
        self.temporal = set()
        self.cache = {}
        self.mask = None
        self.categories = []
        for name in frame.columns:
            col = frame[name].to_numpy()
            if name in position:
                col = np.ascontiguousarray(col, dtype=np.float64)
            elif col.dtype.kind == "M" and name != self.category:
                self.temporal.add(name)
                col = col.astype("datetime64[ns]", copy=False).view(np.int64)
            elif name == self.category or col.dtype.kind not in "iuf":
                values = pd.Categorical(col)
                self.labels[name] = values.categories
                col = values.codes.astype(np.int32)
            self.columns[name] = np.ascontiguousarray(col)
        lon, lat = (self.columns[f] for f in position)
        self.index = ds.SpatialIndex(lon, lat)
        self.attributes = {"x": lon, "y": lat}
        categories = {}
        if self.category and len(frame):
            self.categories = self.labels[self.category].tolist()
            if not 1 <= len(self.categories) <= len(_COLORS):
                raise ValueError(f"DatashaderLayer needs 1 to {len(_COLORS)} distinct categories.")
            codes = self.columns[self.category]
            self.attributes["cat"] = codes
            categories["cat"] = pd.Categorical.from_codes(codes, categories=self.categories)
        size = sum(col.nbytes for col in self.attributes.values())
        mode = layer.get("mode", "auto")
        if mode == "resident" and size > _CLIENT_BYTES:
            raise ValueError("Points exceed the browser memory cap. Use auto or server mode.")
        self.server = mode == "server" or size > _CLIENT_BYTES
        self.service = (
            ds.AggregationService(*_mercator(lon, lat), categories) if self.server else None
        )

    def _select(self, predicates):
        import datashader_rs as ds

        tests = []
        bounds = {}
        for p in predicates:
            if p.field in self.temporal:
                values = tuple(pd.Timestamp(v).value if v is not None else None for v in p.values)
                p = replace(p, values=values)
                tests.append({"where": p.field, "op": "gt", "args": [pd.NaT.value]})
            if p.op == "within":
                if p.fields != self.position:
                    raise ValueError("The lasso must use the map's longitude and latitude fields.")
                shape = p.values[0]
                if isinstance(shape, Box):
                    tests.append({"box": [shape.x0, shape.x1, shape.y0, shape.y1]})
                elif isinstance(shape, Circle):
                    tests.append({"radius": [shape.x, shape.y, shape.radius]})
                elif hasattr(ds.AggregationService, "select_predicates"):
                    # Releases with predicate support can match SQL ST_Contains on edges.
                    words = self.index.select_polygon(shape.rings, strict=True)
                    tests.append({"rows": ds.Selection.from_words(len(self.frame), words)})
                else:
                    tests.append({"polygon": shape.rings})
            elif p.op == "range":
                if p.field in self.labels:
                    raise ValueError("Point ranges need numeric columns.")
                if (
                    p.field in self.position
                    and p.field not in bounds
                    and p.closed == "both"
                    and None not in p.values
                ):
                    bounds[p.field] = p
                else:
                    tests.extend(_range_tests(p))
            elif p.op in ("lt", "le", "gt", "ge") and p.field not in self.labels:
                tests.append({"where": p.field, "op": p.op, "args": list(p.values)})
            elif p.op in ("in", "eq"):
                members = p.values
                if p.field in self.labels:
                    members = [
                        i for i in self.labels[p.field].get_indexer(members).tolist() if i >= 0
                    ]
                if self.columns[p.field].dtype.kind == "f":
                    # Core's membership operation only accepts integer members.
                    tests.append(
                        {
                            "or": [
                                {"where": p.field, "op": "between", "args": [v, v]}
                                for v in members
                            ]
                        }
                    )
                else:
                    tests.append({"where": p.field, "op": "in", "args": list(members)})
            else:
                raise ValueError(f"Point highlights do not support {p.op!r}.")
        if len(bounds) == 2:
            x, y = self.position
            tests.append({"box": [*bounds[x].values, *bounds[y].values]})
        elif bounds:
            tests.extend(_range_tests(next(iter(bounds.values()))))
        return ds.query({"and": tests}, self.columns, index=self.index)

    def highlight(self, selections):
        """Re-evaluate only changed brushes, evicting cleared or superseded masks."""
        cache, errors = {}, {}
        for selection in selections:
            if not selection.predicates or selection.unsupported or selection.index is not None:
                continue
            if selection in self.cache:
                cache[selection] = self.cache[selection]
                continue
            missing = set(selection.fields) - self.columns.keys()
            if missing:
                errors.update(
                    {f: f"Include {f!r} in selectionFields to highlight it." for f in missing}
                )
                continue
            prepared, skipped = NarwhalsQueryable(self.frame)._prepare_predicates(
                selection.predicates
            )
            if skipped:
                errors.update({e.column: e.reason for e in skipped})
                continue
            try:
                cache[selection] = self._select([p for p, _ in prepared])
            except (TypeError, ValueError, OverflowError) as exc:
                errors[selection.fields[0]] = str(exc)
        if self.cache.keys() != cache.keys():
            self.cache = cache
            self.mask = reduce(and_, cache.values()) if cache else None
        return errors

    def aggregate(self, request, overlay):
        """Answer the layer's viewport request, never a client-supplied data query."""
        import datashader_rs as ds
        from datashader_rs.server import AggregateRequest

        w, h = int(request["width"]), int(request["height"])
        if not (
            0 < w <= 16384
            and 0 < h <= 16384
            and w * h * max(1, len(self.categories)) <= 16_777_216
        ):
            raise ValueError("Point aggregate exceeds the pixel budget.")
        req = AggregateRequest(
            x_range=tuple(map(float, request["x_range"])),
            y_range=tuple(map(float, request["y_range"])),
            width=w,
            height=h,
            id=int(request["id"]),
            reduction="count_cat" if self.categories else "count",
            column="cat" if self.categories else None,
        )
        if not overlay or hasattr(self.service, "handle_overlay"):
            return self.service.handle(req, mask=self.mask if overlay else None)
        # datashader-rs 0.1.0 accepts core Selection directly in the reductions,
        # but AggregationService.handle(mask=...) still expects a dense bool array.
        xy = self.service.x, self.service.y
        canvas = req.x_range, req.y_range, w, h
        if self.categories:
            counts = ds.points_count_cat(
                *xy,
                *self.service.category_codes("cat"),
                *canvas,
                parallel=True,
                selection=self.mask,
            )
        else:
            counts = ds.points_aggregate(*xy, *canvas, "count", parallel=True, selection=self.mask)
        return self.service.encode(counts, req)

    def click(self, lon, lat, zoom, source):
        x, y = self.position
        if self.key:
            rows = self.index.nearest(lon, lat, 1)
            if not len(rows):
                return Selection(source=source)
            value = _unwrap_scalar(self.frame[self.key][int(rows[0])])
            return Selection((Predicate(self.key, "in", (value,)),), source)
        dx = 180 / (512 * 2**zoom)
        dy = dx * math.cos(math.radians(lat))
        return from_geometry(
            {
                "type": "tap",
                "bin": {"x0": lon - dx, "x1": lon + dx, "y0": lat - dy, "y1": lat + dy},
            },
            x,
            y,
            source=source,
        )

    def geometry(self, msg, source):
        x, y = self.position
        g = msg["geometry"]
        if not g:
            return Selection(source=source)
        if g["type"] == "box":
            return Selection(
                (Predicate(x, "range", g["x_range"]), Predicate(y, "range", g["y_range"])), source
            )
        west, south, east, north = msg["bounds"]
        shape = simplify_lasso(g["polygon"], (west, east), (south, north), *msg["size"])
        if shape is None:
            return Selection(source=source)
        return Selection((Predicate(x, "within", (shape,), y=y),), source)


class PointMap:
    """One channel and one column cache for the lifetime of a map pane."""

    def __init__(self, view, spec, queryable, schema):
        # panel.ui.DeckGL does not expose layer modules or binary channels.
        from panel_deckgl import DeckGL

        from panel_flowdash.views.base import ChartView
        from panel_flowdash.views.deckgl import (
            BASEMAPS,
            WORLD_VIEW,
            WebGLGuard,
            deckgl_fields,
            fit_view_state,
            position_columns,
        )

        module = _layer_module(os.environ.get("FLOWDASH_DATASHADER_BUNDLE", ""))
        layer = spec["layers"][0]
        fields = deckgl_fields(spec)
        if view.editor is not None and "selectionFields" not in layer:
            for peer in view.editor._component_instances.values():
                if peer is not view and isinstance(peer, ChartView) and "selection" in peer.param:
                    fields.update(peer.spec_fields(peer.spec))
        for selection in view._linked_selections:
            fields.update(selection.fields)
        columns = [c for c in schema if c in fields]
        limit = _COLUMN_BYTES // (8 * len(columns))
        frame = queryable_frame(queryable, columns=columns, limit=limit + 1)
        if len(frame) > limit or frame.estimated_size() > _COLUMN_BYTES:
            raise ValueError(
                "Point columns exceed the memory cap. Filter the source or project fewer columns."
            )
        self.view = view
        self.data = PointData(frame, position_columns(spec), layer)
        self.ready = False
        self.tool = pn.ui.RadioButtonGroup(
            options=["Pan", "Box", "Lasso"], value="Pan", size="small", margin=0
        )
        self.tool.param.watch(self._tool, "value")
        clear = pn.ui.Button(label="Clear", size="small", variant="text", margin=0)
        clear.on_click(lambda _: self._publish(Selection(source=view.node_id())))
        controls = [self.tool, clear]
        for label, color in zip(self.data.categories, _COLORS, strict=False):
            chip = pn.ui.Chip(
                label=str(label),
                size="small",
                variant="outlined",
                margin=2,
                sx={"borderColor": color, "borderLeftWidth": 6},
            )
            chip.on_click(lambda _, label=label: self._legend(label))
            controls.append(chip)
        state = spec.get("initialViewState")
        if not state:
            # The ordinary fit helper converts every coordinate to a Python scalar.
            sample = frame[:: max(1, len(frame) // 5000)]
            state = fit_view_state(spec, sample) or dict(WORLD_VIEW)
        rendered = {
            "@@type": "DatashaderLayer",
            "id": "points",
            "server": self.data.server,
            "labels": [str(i) for i in range(len(self.data.categories))],
            "colors": list(_COLORS[: len(self.data.categories)]),
        }
        if not self.data.server:
            rendered["data"] = {"length": len(frame), "attributes": self.data.attributes}
        self.pane = DeckGL(
            {
                **spec,
                "layers": [rendered],
                "mapStyle": spec.get("mapStyle", BASEMAPS["dark"]),
                "initialViewState": state,
            },
            layer_modules={"points": module},
            tooltips=False,
            margin=0,
            sizing_mode="stretch_both",
        )
        self.pane.on_layer_msg("points", self._message)
        self.pane.on_click(self._click)
        self.layout = pn.ui.Column(
            pn.ui.FlexBox(*controls, align_items="center", margin=0),
            WebGLGuard(margin=0),
            self.pane,
            margin=0,
            sizing_mode="stretch_both",
        )

    def _publish(self, selection):
        if self.view._points is not self:
            return
        self.view.selection = selection
        # Standalone and unlinked maps do not get the dashboard callback.
        if self.view.editor is None or selection not in self.view._linked_selections:
            self.view._update_highlights()

    def _legend(self, value):
        self._publish(
            Selection((Predicate(self.data.category, "in", (value,)),), self.view.node_id())
        )

    def _click(self, event):
        if self.tool.value == "Pan" and event.coordinate:
            zoom = self.pane.view_state.get(
                "zoom", self.pane.object["initialViewState"].get("zoom", 0)
            )
            self._publish(self.data.click(*event.coordinate[:2], zoom, self.view.node_id()))

    def _tool(self, *_):
        tool = self.tool.value.lower() if self.tool.value != "Pan" else None
        self.pane.send_layer_msg("points", {"kind": "tool", "tool": tool})

    def _message(self, event):
        msg = event.msg
        if msg["kind"] == "ready":
            self.ready = True
            self._tool()
            self._send_overlay()
        elif msg["kind"] == "geometry":
            self._publish(self.data.geometry(msg, self.view.node_id()))
        elif msg["kind"] == "aggregate" and self.data.server:
            reply = {"kind": "aggregate", "token": msg["token"]}
            try:
                frame = self.data.aggregate(msg["request"], msg["overlay"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                event.reply({**reply, "error": str(exc)})
            else:
                event.reply(reply, [frame])

    def _send_overlay(self):
        mask = self.data.mask
        buffers = [mask.encode()] if mask is not None and not self.data.server else []
        self.pane.send_layer_msg(
            "points", {"kind": "highlight", "active": mask is not None}, buffers
        )

    def highlight(self, selections):
        own = self.view.selection
        if not own.empty and own not in selections:
            selections = (*selections, own)
        previous = self.data.cache.keys()
        errors = self.data.highlight(selections)
        if self.ready and previous != self.data.cache.keys():
            self._send_overlay()
        return errors
