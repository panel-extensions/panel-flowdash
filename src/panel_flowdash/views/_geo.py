"""Optional GeoDataFrame helpers without speculatively importing geopandas or shapely."""

from __future__ import annotations

import json
import sys
import typing as t

LONGITUDE_NAMES = ("lon", "lng", "long", "longitude", "xlong", "x_long")
LATITUDE_NAMES = ("lat", "latitude", "ylat", "y_lat")


def is_geodataframe(df: t.Any) -> bool:
    """Return whether *df* is a geopandas GeoDataFrame without importing geopandas."""
    gpd = sys.modules.get("geopandas")
    return gpd is not None and isinstance(df, gpd.GeoDataFrame)


def geometry_columns(df: t.Any) -> list[str]:
    """Return the geometry column names of *df*, or an empty list if none."""
    gpd = sys.modules.get("geopandas")
    if gpd is None or not hasattr(df, "columns"):
        return []
    return [str(c) for c in df.columns if isinstance(df[c].dtype, gpd.array.GeometryDtype)]


def geometry_to_wkt(df: t.Any) -> t.Any:
    """Return a copy of *df* with geometry columns converted to WKT strings."""
    geom_cols = geometry_columns(df)
    if not geom_cols:
        return df
    import pandas as pd

    gpd = sys.modules["geopandas"]
    out = pd.DataFrame(df).copy()
    for col in geom_cols:
        out[col] = gpd.GeoSeries(out[col]).to_wkt()
    return out


def geometry_to_geojson(df: t.Any, clockwise: bool = False) -> dict[str, t.Any]:
    """Return a GeoDataFrame as a GeoJSON FeatureCollection dict.

    When *clockwise* is True, winds polygon exterior rings clockwise for
    Vega-Lite / d3-geo spherical rendering.
    """
    if clockwise:
        from packaging.version import Version

        shapely = sys.modules.get("shapely")
        if shapely is None:
            import shapely  # type: ignore[no-redef]

        geometry = df.geometry.name
        if Version(shapely.__version__) >= Version("2.1"):
            oriented = shapely.orient_polygons(df.geometry.array, exterior_cw=True)
        else:
            from shapely.geometry import MultiPolygon, Polygon
            from shapely.geometry.polygon import orient

            def wind(geom: t.Any) -> t.Any:
                if isinstance(geom, Polygon):
                    return orient(geom, sign=-1.0)
                if isinstance(geom, MultiPolygon):
                    return MultiPolygon([orient(part, sign=-1.0) for part in geom.geoms])
                return geom

            oriented = [wind(geom) for geom in df.geometry]
        df = df.assign(**{geometry: oriented})
    return json.loads(df.to_json(default=str))
