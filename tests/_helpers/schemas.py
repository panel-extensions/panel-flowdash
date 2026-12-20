_PRE_SETTINGS_SCHEMA = """
    CREATE TABLE dashboards (
        dashboard_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        title TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        items_json TEXT NOT NULL DEFAULT '[]',
        edges_json TEXT NOT NULL DEFAULT '[]',
        tile_layout_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        breakpoints_json TEXT NOT NULL DEFAULT '[]',
        responsive_layouts_json TEXT NOT NULL DEFAULT '{}',
        permission_json TEXT NOT NULL DEFAULT '{}',
        reference_width_json TEXT NOT NULL DEFAULT 'null'
    )
"""


# The SQLite schema written by releases with dashboard model version 3.
_V3_SCHEMA = """
    CREATE TABLE dashboards (
        dashboard_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        title TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        items_json TEXT NOT NULL DEFAULT '[]',
        edges_json TEXT NOT NULL DEFAULT '[]',
        tile_layout_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        breakpoints_json TEXT NOT NULL DEFAULT '[]',
        responsive_layouts_json TEXT NOT NULL DEFAULT '{}',
        permission_json TEXT NOT NULL DEFAULT '{}',
        reference_width_json TEXT NOT NULL DEFAULT 'null',
        settings_json TEXT NOT NULL DEFAULT '{}',
        revision INTEGER NOT NULL DEFAULT 0
    )
"""
