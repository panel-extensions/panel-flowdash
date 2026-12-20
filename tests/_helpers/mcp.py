from __future__ import annotations

import getpass

import pytest

from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import PROJECT_FILE

ME = getpass.getuser()


@pytest.fixture
def sections(sections):
    """Give each test an isolated copy of the project section registry."""
    # Ensure MCP section is registered.
    import panel_flowdash.admin.mcp  # noqa: F401

    return sections


def _app(tmp_path, text="", **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n{text}")
    params.setdefault("auth_config", AuthConfig())
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=params.pop("store", MemoryAssetStore()),
        notifications=False,
        include_builtin_components=False,
        **params,
    )
