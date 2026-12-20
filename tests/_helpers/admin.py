import getpass

from panel_flowdash import register
from panel_flowdash.admin import ADMIN_ROUTE
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE

ADMINS = AuthConfig(
    user_groups={getpass.getuser(): frozenset({"admins"})}, admin_groups=frozenset({"admins"})
)


ME = getpass.getuser()


@register(page=False, component=True, title="Number", provides=[{"key": "value", "type": "int"}])
def number(config):
    return "number"


@register(page=False, component=True, title="Image", tags=["media"])
def image(config):
    return "image"


@register(page=False, component=True, title="Map", aliases=["Old/map"])
def map_view(config):
    return "map"


NUMBER, IMAGE, MAP = "T/number", "T/image", "T/map"


COMPONENTS = {NUMBER: number, IMAGE: image, MAP: map_view}


def _app(tmp_path, text="", store=None, identity=None, admins=(ME,), **params):
    general = f"general:\n  admins: [{', '.join(admins)}]\n" if admins else ""
    (tmp_path / PROJECT_FILE).write_text(general + text)
    params.setdefault("auth_config", AuthConfig())
    params.setdefault("notifications", False)
    app = FlowDashApp(
        registry=normalize_components(COMPONENTS),
        project_dir=tmp_path,
        store=store if store is not None else MemoryAssetStore(),
        include_builtin_components=False,
        **params,
    )
    if identity is not None:
        app._identity = identity
    return app


def _section(app, name):
    return app._admin_view(f"{ADMIN_ROUTE}/{name}").view(name)


def admin_app(tmp_path, **params):
    params.setdefault("auth_config", ADMINS)
    params.setdefault("include_builtin_components", False)
    return FlowDashApp(registry={}, project_dir=tmp_path, store=MemoryAssetStore(), **params)


def configured_app(tmp_path, text="", **params):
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
