import panel as pn

from panel_flowdash.app import ASSET_ROUTE_PREFIX


def _open(app, search=""):
    model = app.store.create_asset(app._user_id, "Plant")
    pn.state.location.param.update(pathname=f"{ASSET_ROUTE_PREFIX}{model.asset_id}", search=search)
    app._load_dashboard_sync(model.asset_id, edit="edit=true" in search)
    return model
