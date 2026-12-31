"""One example project in one checkout, isolated from the other project's imports."""

from __future__ import annotations

import asyncio
import gc
import os
import shutil
import sys
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import panel as pn
from bench_helpers import dispose_doc, message_bytes, session_doc
from bokeh.core.json_encoder import serialize_json
from bokeh.document import Document
from bokeh.document.events import DocumentPatchedEvent
from bokeh.io.doc import patch_curdoc
from bokeh.protocol import Protocol
from panel.io.document import MockSessionContext

import panel_flowdash
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, AssetModel
from panel_flowdash.auth import resolve_identity
from panel_flowdash.command.serve import _load_project_init, _project_options


def setup(project, directory):
    """Use the CLI's factory with a fresh store, one saved chat and a report copy."""
    pn.config.inline = False
    path = directory / project
    shutil.copytree(
        Path("examples") / project,
        path,
        ignore=shutil.ignore_patterns(".flowdash", "__pycache__", "assets.db*"),
    )
    os.environ[f"{project.upper()}_DB"] = str(path / "assets.db")
    sys.path.insert(0, str(path))
    module = _load_project_init(path, None)
    store = module.store
    options = _project_options(module, path)
    user = resolve_identity().user
    if project == "wind_energy":
        chat = store.create_asset(user, "Wind chat", kind=CHAT_KIND)
        options.setdefault("chats", True)
        paths = {
            "Browse": "/?view=browse",
            "Fleet Overview": "/asset/wind-overview",
            "Fleet Layout": "/asset/wind-overview?edit=true&view=layout",
            "Saved Chat": f"/asset/{chat.asset_id}",
        }
    else:
        options.setdefault("home_dashboard", "city-climate")
        report = store.get_asset("city-climate").to_dict()
        report.update(
            asset_id="climate-report", kind=REPORT_KIND, title="City Climate report", user_id=user
        )
        store.save_asset(AssetModel.from_dict(report))
        paths = {"Climate": "/", "Climate report": "/asset/climate-report"}
    options.update(admin_link=False, notifications=False)
    factory = FlowDashApp.build_routes(path, store=store, **options)["/"]
    return factory, paths


def sample(factory, path):
    """Time a served session, counting its patches before serializing the final page."""
    gc.collect()
    doc = Document()
    session = RouteSession(doc)
    url = session.url = urlsplit(path)
    doc._session_context = lambda: session
    events = []
    try:
        with session_doc(doc, url.path, "?" + url.query if url.query else ""):
            pn.state.location._path_anchor = "/"
            start = perf_counter()
            app = factory()
            built = perf_counter()
            doc.add_root(app.__panel__().get_root(doc))
            rooted = perf_counter()
            # The browser pulls the shell before onload. Only later changes are patches.
            serialize_json(doc.to_json())
            doc.models.flush_synced()
            doc.on_change(events.append)
            connected = perf_counter()
            for callback, _ in pn.state._onload.pop(doc, ()):
                result = callback()
                if asyncio.iscoroutine(result):
                    asyncio.run(result)
            loaded = perf_counter()
            protocol = Protocol()
            with patch_curdoc(doc):
                patch_bytes = sum(
                    message_bytes(protocol.create("PATCH-DOC", [event]))
                    for event in events
                    if isinstance(event, DocumentPatchedEvent)
                )
            sent = perf_counter()
            # Serializing the full page before the patches would mark its new models synced.
            payload = doc.to_json()
            serialized = perf_counter()
            doc_bytes = len(serialize_json(payload).encode())
            encoded = perf_counter()
            return {
                "total ms": (sent - start) * 1000,
                "factory ms": (built - start) * 1000,
                "root ms": (rooted - built) * 1000,
                "shell JSON ms": (connected - rooted) * 1000,
                "route ms": (loaded - connected) * 1000,
                "patch ms": (sent - loaded) * 1000,
                "to_json ms": (serialized - sent) * 1000,
                "encode ms": (encoded - serialized) * 1000,
                "document bytes": doc_bytes,
                "models": len(doc.models),
                "patch bytes": patch_bytes,
            }
    finally:
        dispose_doc(doc)


def run(pipe, project, directory):
    """Answer sample requests until the driver sends None to start the real server."""
    if (
        Path(panel_flowdash.__file__).resolve().parent
        != (Path.cwd() / "src/panel_flowdash").resolve()
    ):
        raise RuntimeError(f"Wrong checkout: {panel_flowdash.__file__} for {Path.cwd()}")
    factory, paths = setup(project, directory)
    pipe.send(paths)
    while name := pipe.recv():
        pipe.send(sample(factory, paths[name]))
    server = pn.serve(
        {"/": factory},
        subpaths=True,
        port=0,
        address="127.0.0.1",
        show=False,
        start=False,
        verbose=False,
        unused_session_lifetime_milliseconds=1500,
        check_unused_sessions_milliseconds=1000,
    )
    server.start()
    pipe.send(server.port)
    server.io_loop.start()


class RouteSession(MockSessionContext):
    """Make the request and location agree, as they do behind `flowdash serve`."""

    @property
    def request(self):
        request = super().request
        request.app_path = request.path = self.url.path
        request.uri = self.url.geturl()
        request.protocol = "http"
        request.host = "127.0.0.1"
        return request

    @property
    def server_context(self):
        return True
