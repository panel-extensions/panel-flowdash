"""Selection shapes in data coordinates and point tests for tabular backends."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cached_property
from itertools import batched, pairwise
from numbers import Real

import narwhals as nw
import numpy as np
import shapely

_MAX_POLYGON_EDGES = 2048


def _finite(value):
    if not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError("Shape coordinates must be finite numbers.")
    return float(value)


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle, including its boundary."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self):
        """Normalize corners so dragging in either direction gives the same box."""
        for axis in ("x", "y"):
            a, b = sorted(_finite(getattr(self, axis + i)) for i in "01")
            object.__setattr__(self, axis + "0", a)
            object.__setattr__(self, axis + "1", b)

    @property
    def bounds(self):
        return self.x0, self.y0, self.x1, self.y1

    def to_dict(self):
        return {"type": "Box", "coordinates": [[self.x0, self.y0], [self.x1, self.y1]]}


@dataclass(frozen=True)
class Circle:
    """A disk in data units, including its boundary."""

    x: float
    y: float
    radius: float

    def __post_init__(self):
        """Validate the centre and nonnegative radius."""
        for name in ("x", "y", "radius"):
            object.__setattr__(self, name, _finite(getattr(self, name)))
        if self.radius < 0:
            raise ValueError("A circle's radius cannot be negative.")

    @property
    def bounds(self):
        r = self.radius
        return self.x - r, self.y - r, self.x + r, self.y + r

    def to_dict(self):
        return {"type": "Circle", "coordinates": [self.x, self.y], "radius": self.radius}


@dataclass(frozen=True)
class Polygon:
    """One exterior ring or a sequence of disjoint exterior rings, without holes.

    Rings may be open or closed. As in ST_Contains, points on an edge are outside.
    """

    rings: tuple[tuple[tuple[float, float], ...], ...]

    def __post_init__(self):
        """Freeze vertices and close each ring before checking its topology."""
        rings = tuple(self.rings)
        if not rings or not len(rings[0]):
            raise ValueError("A polygon needs a ring of points.")
        if isinstance(rings[0][0], Real):
            rings = (rings,)
        closed = []
        for ring in rings:
            points = tuple((_finite(x), _finite(y)) for x, y in ring)
            if len(set(points)) < 3:
                raise ValueError("A polygon needs at least three distinct points.")
            closed.append(points if points[0] == points[-1] else (*points, points[0]))
        if sum(len(ring) - 1 for ring in closed) > _MAX_POLYGON_EDGES:
            raise ValueError(f"A polygon can have at most {_MAX_POLYGON_EDGES} edges.")
        object.__setattr__(self, "rings", tuple(closed))
        if not self.geometry.is_valid:
            raise ValueError("Polygon rings must not cross themselves or each other.")

    @cached_property
    def geometry(self):
        parts = [shapely.Polygon(ring) for ring in self.rings]
        return parts[0] if len(parts) == 1 else shapely.MultiPolygon(parts)

    @property
    def bounds(self):
        return self.geometry.bounds

    def to_dict(self):
        rings = [[list(point) for point in ring] for ring in self.rings]
        if len(rings) == 1:
            return {"type": "Polygon", "coordinates": rings}
        return {"type": "MultiPolygon", "coordinates": [[ring] for ring in rings]}


Shape = Box | Circle | Polygon


def shape_from_dict(data):
    """Read the GeoJSON-like shape stored in a within predicate."""
    try:
        coords = data["coordinates"]
        match data["type"]:
            case "Box":
                a, b = coords
                return Box(*a, *b)
            case "Circle":
                return Circle(*coords, data["radius"])
            case "Polygon":
                (ring,) = coords
                return Polygon(ring)
            case "MultiPolygon":
                return Polygon(tuple(ring for (ring,) in coords))
            case other:
                raise ValueError(f"Unknown selection shape {other!r}.")
    except (KeyError, TypeError) as exc:
        raise ValueError("Malformed selection shape.") from exc


def simplify_lasso(points, x_range=None, y_range=None, width=200, height=200) -> Polygon | None:
    """Simplify a lasso to one pixel, using the gesture's extent for unknown ranges.

    Crossings split the path into lobes. Only exterior rings are kept, so holes
    in a drawn lasso are filled. Return None if no lobe covers a square pixel.
    """
    if width <= 0 or height <= 0:
        raise ValueError("A lasso needs positive plot dimensions.")
    points = np.asarray(points, dtype=float)
    if (
        points.ndim != 2
        or points.shape[1] != 2
        or len(points) < 3
        or not np.isfinite(points).all()
    ):
        raise ValueError("A lasso needs at least three finite coordinate pairs.")
    extent = np.ptp(points, axis=0)
    if not extent.all():
        return None
    spans = [
        span if bounds is None or None in bounds else abs(bounds[1] - bounds[0])
        for span, bounds in zip(extent, (x_range, y_range), strict=True)
    ]
    scale = np.divide(spans, [width, height])
    if not np.all(np.isfinite(scale) & (scale > 0)):
        raise ValueError("A lasso needs nonzero axis ranges and positive plot dimensions.")
    # Simplify the pointer path before splitting crossings into separate lobes.
    screen = points / scale
    path = shapely.LineString(screen).simplify(1, preserve_topology=False)
    if len(path.coords) < 3:
        return None
    # Compute intersections in data coordinates. Rescaling touching lobes
    # separately can turn a shared vertex into an overlap through rounding.
    vertices = dict(zip(map(tuple, screen), points, strict=True))
    polygon = shapely.Polygon([vertices[p] for p in path.coords])
    if not polygon.is_valid:
        # make_valid can return a collection containing both a MultiPolygon
        # and line segments where the pointer retraced its path.
        parts = shapely.get_parts(shapely.get_parts(shapely.make_valid(polygon)))
        polygon = shapely.union_all(
            [shapely.Polygon(p.exterior) for p in parts if isinstance(p, shapely.Polygon)]
        )
    pixel_area = scale[0] * scale[1]
    rings = [list(p.exterior.coords) for p in shapely.get_parts(polygon) if p.area >= pixel_area]
    return Polygon(rings) if rings else None


def within_mask(shape: Shape, x, y):
    """Test only the candidate points against the geometry, not the whole frame."""
    x, y = np.broadcast_arrays(x, y)
    left, bottom, right, top = shape.bounds
    mask = (x >= left) & (x <= right) & (y >= bottom) & (y <= top)
    if isinstance(shape, Box):
        return mask
    idx = np.nonzero(mask)
    if isinstance(shape, Circle):
        mask[idx] = (x[idx] - shape.x) ** 2 + (y[idx] - shape.y) ** 2 <= shape.radius**2
    else:
        geometry = shape.geometry
        shapely.prepare(geometry)
        mask[idx] = shapely.contains_xy(geometry, x[idx], y[idx])
    return mask


def _edges(shape):
    for ring in shape.rings:
        for (x0, y0), (x1, y1) in pairwise(ring):
            if y1 < y0:
                yield x1, y1, x0, y0
            else:
                yield x0, y0, x1, y1


def within_sql(shape: Shape, x: str, y: str, *, spatial: bool = False, flag: bool = False) -> str:
    """Build a SQL predicate for trusted, already quoted column expressions *x* and *y*."""
    left, bottom, right, top = shape.bounds
    bbox = f"({x} BETWEEN {left} AND {right} AND {y} BETWEEN {bottom} AND {top})"
    if isinstance(shape, Box):
        return bbox
    if isinstance(shape, Circle):
        dx, dy = f"({x} - {shape.x:.17e})", f"({y} - {shape.y:.17e})"
        test = f"{dx} * {dx} + {dy} * {dy} <= {shape.radius**2}"
    elif spatial:
        wkt = shapely.to_wkt(shape.geometry, rounding_precision=-1)
        test = f"ST_Contains(ST_GeomFromText('{wkt}'), ST_Point({x}, {y}))"
    else:
        # Count crossings of a horizontal ray. Half-open y intervals count a
        # shared vertex once. Reject points on any edge, including horizontal ones.
        terms = []
        for x0, y0, x1, y1 in _edges(shape):
            if y0 == y1:
                edge = f"{y} = {y0} AND {x} BETWEEN {min(x0, x1)} AND {max(x0, x1)}"
                terms.append(f"CASE WHEN {edge} THEN NULL ELSE 0 END")
                continue
            # Exponent literals keep integer columns out of fixed-precision DECIMAL arithmetic.
            cross = f"(({x} - {x0:.17e}) * {y1 - y0:.17e} - ({y} - {y0:.17e}) * {x1 - x0:.17e})"
            terms.append(
                f"CASE WHEN {y} BETWEEN {y0} AND {y1} THEN "
                f"CASE WHEN {cross} = 0 THEN NULL WHEN {y} < {y1} AND {cross} < 0 THEN 1 ELSE 0 END "
                "ELSE 0 END"
            )
        # A flat sum parses as a left-deep tree and hits SQL expression depth
        # limits. Pairwise addition also preserves NULL for boundary points.
        while len(terms) > 1:
            terms = [f"({' + '.join(pair)})" for pair in batched(terms, 2)]
        test = f"COALESCE({terms[0]} % 2 = 1, FALSE)"
    # An AND in a projection evaluates both operands for every row in DuckDB.
    # CASE limits expensive geometry tests to candidates even inside SUM.
    if flag:
        return f"CASE WHEN {bbox} THEN ({test}) ELSE FALSE END"
    return f"{bbox} AND ({test})"


def within_expr(shape: Shape, x: nw.Expr, y: nw.Expr) -> nw.Expr:
    """Ray casting for lazy Narwhals backends without geometry functions."""
    left, bottom, right, top = shape.bounds
    bbox = (x >= left) & (x <= right) & (y >= bottom) & (y <= top)
    if isinstance(shape, Box):
        return bbox
    if isinstance(shape, Circle):
        return bbox & ((x - shape.x) ** 2 + (y - shape.y) ** 2 <= shape.radius**2)
    edges, hits = [], []
    for x0, y0, x1, y1 in _edges(shape):
        if y0 == y1:
            edge = (y == y0) & (x >= min(x0, x1)) & (x <= max(x0, x1))
            edges.append(edge)
            continue
        cross = (x - x0) * (y1 - y0) - (y - y0) * (x1 - x0)
        edge = (y >= y0) & (y <= y1) & (cross == 0)
        hit = (y >= y0) & (y < y1) & (cross < 0)
        edges.append(edge)
        hits.append(hit.cast(nw.Int32))
    return (
        bbox & ~nw.any_horizontal(edges, ignore_nulls=False) & (nw.sum_horizontal(hits) % 2 == 1)
    )
