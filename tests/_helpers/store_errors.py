import sys

import pytest

from panel_flowdash.app import FlowDashApp
from tests._helpers.projects import _create_project


@pytest.fixture
def make_app(tmp_path, location):
    _create_project(tmp_path)
    sys.path.insert(0, str(tmp_path))

    async def make(store):
        instance = FlowDashApp(project_dir=tmp_path, store=store, include_builtin_components=False)
        await instance._ensure_components_loaded()
        instance.notices = []
        notify = lambda severity, message, duration=3000: instance.notices.append(
            (severity, message)
        )
        instance._notify = notify
        instance._editor._notify = notify
        return instance

    try:
        yield make
    finally:
        sys.path.remove(str(tmp_path))
