import pytest

from panel_flowdash.app import FlowDashApp
from tests._helpers.projects import project_package


@pytest.fixture
def make_app(tmp_path, location):
    async def make(store):
        instance = FlowDashApp(
            project_dir=project_dir,
            package=package,
            store=store,
            include_builtin_components=False,
        )
        await instance._ensure_components_loaded()
        instance.notices = []
        notify = lambda severity, message, duration=3000: instance.notices.append(
            (severity, message)
        )
        instance._notify = notify
        instance._editor._notify = notify
        return instance

    with project_package(tmp_path) as (project_dir, package):
        yield make
