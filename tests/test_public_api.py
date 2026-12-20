"""The public API hosts such as Lumen use in place of panel-flowdash's private names."""

import ast
import importlib
import importlib.util
import re
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    FlowDash,
    current_dashboard,
    dashboard_context,
    preview_context,
    preview_off_loop,
    project as project_module,
    register,
    using_dashboard,
)
from panel_flowdash.agent.ops import DashboardOps, OperationError
from panel_flowdash.project import (
    FILE_LOCK,
    Project,
    ProjectError,
    SectionError,
    current_raw_section,
    load_project,
    parse_project,
    parse_project_data,
    register_section,
)
from panel_flowdash.turns import agent_edits
from panel_flowdash.ui.inspector import hooked_preview
from panel_flowdash.ui.node_card import node_preview_value
from panel_flowdash.ui.node_preview import (
    call_definition_hook,
    call_preview_hook,
    hook_preview,
    run_off_loop,
)
from tests._helpers.editors import COMPONENTS


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(project_module, "_SECTIONS", {})
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)
    monkeypatch.setattr(project_module, "_entry_points_loading", False)


def _limits(section):
    if not isinstance(section.value, dict):
        raise SectionError("`limits` is a mapping.")
    return dict(section.value)


@pytest.fixture
def project_file(tmp_path, registry):
    register_section("limits", _limits)
    path = tmp_path / "flowdash.yaml"
    path.write_text("limits:\n  rows: 10\n", encoding="utf-8")
    return path


# Project files


def test_parse_project_data_gives_raw_data_and_positions():
    data, positions = parse_project_data("limits:\n  rows: 10\n", "f.yaml")
    assert data == {"limits": {"rows": 10}}
    assert positions[("limits", "rows")] == (2, 9)
    assert project_module._parse is parse_project_data


def test_parse_project_data_reports_bad_yaml():
    with pytest.raises(ProjectError, match="Not valid YAML"):
        parse_project_data("limits: [", "f.yaml")


def test_file_lock_is_the_lock_project_writes_take():
    assert project_module._FILE_LOCK is FILE_LOCK
    assert FILE_LOCK.acquire(blocking=False)
    FILE_LOCK.release()


def test_lazy_load_loads_no_section_until_asked(tmp_path, registry):
    calls = []

    def loader(section):
        calls.append(section.name)
        raise SectionError("wrong")

    register_section("limits", loader)
    path = tmp_path / "flowdash.yaml"
    path.write_text("limits: {rows: 1}\n", encoding="utf-8")
    project = load_project(path, {"a": 1}, lazy=True)
    assert calls == [] and project.data == {"limits": {"rows": 1}}
    assert project.context == {"a": 1}
    with pytest.raises(ProjectError, match="wrong"):
        project.get("limits")
    with pytest.raises(ProjectError):
        load_project(path)


def test_load_all_loads_each_section(registry):
    register_section("limits", _limits)
    project = parse_project("limits: {rows: 1}\n", lazy=True)
    project.load_all()
    assert project._values == {"limits": {"rows": 1}}
    assert not hasattr(Project, "_load_all")


def test_current_raw_section_reads_the_file_again(project_file):
    project = load_project(project_file)
    project_file.write_text("limits:\n  rows: 20\n", encoding="utf-8")
    current = current_raw_section(project, "limits")
    assert current == {"rows": 20}
    current["rows"] = 30
    assert current_raw_section(project, "limits") == {"rows": 20}
    assert current_raw_section(project, "other", {}) == {}


def test_current_raw_section_without_a_file_reads_the_project():
    project = Project(data={"limits": {"rows": 1}})
    assert current_raw_section(project, "limits") == {"rows": 1}


def test_current_raw_section_reports_a_broken_file(project_file):
    project = load_project(project_file)
    project_file.write_text("limits: [", encoding="utf-8")
    with pytest.raises(ProjectError, match="Not valid YAML"):
        current_raw_section(project, "limits")


def test_update_changes_the_section_as_the_file_has_it_now(project_file):
    project = load_project(project_file)
    project_file.write_text("limits:\n  rows: 20\n", encoding="utf-8")

    def change(limits):
        assert FILE_LOCK._is_owned()
        return {**limits, "cols": 3}

    assert project.update("limits", change) == {"rows": 20, "cols": 3}
    assert load_project(project_file).get("limits") == {"rows": 20, "cols": 3}
    assert project.get("limits") == {"rows": 20, "cols": 3}


def test_update_of_a_missing_section_starts_from_none(project_file):
    project = load_project(project_file)
    project.update("notes", lambda value: value or {"first": True})
    assert load_project(project_file).raw("notes") == {"first": True}


def test_an_error_in_update_leaves_the_file_alone(project_file):
    project = load_project(project_file)
    before = project_file.read_text(encoding="utf-8")

    def change(limits):
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        project.update("limits", change)
    assert project_file.read_text(encoding="utf-8") == before


def test_update_keeps_concurrent_changes(project_file):
    project = load_project(project_file)

    def add(key):
        project.update("limits", lambda limits: {**limits, key: 1})

    threads = [threading.Thread(target=add, args=(f"k{i}",)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(load_project(project_file).get("limits")) == {"rows", *(f"k{i}" for i in range(8))}


# Editor lookups


@register(page=False, component=True, title="Counter")
class Counter(Viewer):
    value = param.Integer(default=None, allow_None=True)
    other = param.Integer(default=None, allow_None=True)

    def __panel__(self):
        return "counter"


@pytest.fixture
def editor():
    editor = FlowDash(
        components={**COMPONENTS, "T/counter": Counter},
        include_builtin_components=False,
        notifications=False,
    )
    editor.new_dashboard("Mine")
    yield editor
    editor.dispose()


def test_node_names_and_ids(editor):
    ops = DashboardOps(editor)
    ops.add_node("T/number", name="base")
    instance = ops.instance_id("base")
    assert editor.node_name(instance) == "base"
    assert editor.node_names() == {instance: "base"}
    assert not hasattr(editor, "_node_name") and not hasattr(editor, "_node_names")
    assert ops.tile_item(instance)["instance_id"] == instance
    with pytest.raises(OperationError, match=r"No node 'bsae'.*base"):
        ops.instance_id("bsae")


def test_node_component_is_the_live_component(editor):
    ops = DashboardOps(editor)
    ops.add_node("T/counter", name="counter")
    ops.add_node("T/number", name="base")
    counter = editor.node_component(ops.instance_id("counter"))
    assert isinstance(counter, Counter)
    assert editor.node_id(counter) == ops.instance_id("counter")
    assert editor.node_component(ops.instance_id("base")) is None
    assert editor.node_component("missing") is None


def test_node_inputs_lists_the_edges_into_a_node(editor):
    ops = DashboardOps(editor)
    ops.add_node("T/number", name="base")
    ops.add_node("T/counter", name="counter")
    ops.connect("base.value", "counter.value")
    ops.connect("base.value", "counter.other")
    base, counter = ops.instance_id("base"), ops.instance_id("counter")
    inputs = editor.node_inputs(counter)
    assert [(e["source"], e["source_port"], e["target_port"]) for e in inputs] == [
        (base, "value", "value"),
        (base, "value", "other"),
    ]
    assert [e["target_port"] for e in editor.node_inputs(counter, "other")] == ["other"]
    assert editor.node_inputs(base) == []
    inputs[0]["source"] = "changed"
    assert editor.node_inputs(counter, "value")[0]["source"] == base


def test_using_dashboard_makes_the_editor_current_inside_the_block(editor):
    assert current_dashboard() is None
    other = FlowDash(components=COMPONENTS, include_builtin_components=False, notifications=False)
    try:
        editor.context["host.key"] = 1
        with using_dashboard(editor) as current:
            assert current is editor
            assert current_dashboard() is editor
            assert dashboard_context()["host.key"] == 1
            with using_dashboard(other):
                assert current_dashboard() is other
            assert current_dashboard() is editor
        assert current_dashboard() is None
        assert dict(dashboard_context()) == {}
    finally:
        other.dispose()


def test_keep_tile_placement_takes_a_tile_out_of_the_deferred_layout(editor):
    editor._defer_tile_layout("run")
    editor._deferred_tiles.update({"a", "b"})
    editor._deferred_by_run["run"] = {"a", "b"}
    editor.keep_tile_placement("a")
    assert editor._deferred_tiles == {"b"}
    assert editor._deferred_by_run["run"] == {"b"}


def test_keep_tile_placement_without_a_request_does_nothing(editor):
    editor.keep_tile_placement("missing")


def test_an_editor_made_with_explore_shows_the_explore_view(editor):
    with agent_edits(run="run-1", question="Double it"):
        editor.add_component("T/number", instance_id="base")
    model = editor.to_model()
    explore = FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        dashboard=model,
        editable=False,
        explore=True,
    )
    try:
        assert explore.surface == "explore"
        assert [turn.question for turn in explore.turns] == ["Double it"]
        assert not explore.dirty
    finally:
        explore.dispose()


def test_an_editor_made_on_the_report_surface_shows_it(editor):
    report = FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        surface="report",
    )
    try:
        assert report.surface == "report" and not report.explore
    finally:
        report.dispose()


# Preview hooks


class Hooked:
    def __init__(self):
        self.seen = []

    def __flowdash_preview__(self, output=None):
        self.seen.append(("preview", preview_context(), output))
        return "text"

    def __flowdash_definition__(self):
        self.seen.append(("definition", preview_context()))
        return ("yaml", "a: 1")


def test_preview_context_names_the_caller_inside_the_hook():
    hooked = Hooked()
    call_preview_hook(hooked, output="out", caller="inspector")
    hook_preview(hooked, output="out", caller="card")
    call_definition_hook(hooked, caller="code_panel")
    hooked_preview(1, hooked, "out")
    hooked_preview(1, hooked, "out", caller="code_panel")
    call_preview_hook(hooked)
    hook_preview(hooked)
    call_definition_hook(hooked)
    assert hooked.seen == [
        ("preview", "inspector", "out"),
        ("preview", "card", "out"),
        ("definition", "code_panel"),
        ("preview", "inspector", "out"),
        ("preview", "code_panel", "out"),
        ("preview", None, None),
        ("preview", None, None),
        ("definition", None),
    ]
    assert preview_context() is None


def test_preview_context_is_reset_when_the_hook_fails():
    class Failing:
        def __flowdash_preview__(self):
            raise ValueError("boom")

    assert call_preview_hook(Failing(), caller="card") is None
    assert preview_context() is None


def test_preview_context_is_per_thread():
    seen = {}

    class Slow:
        def __flowdash_preview__(self):
            seen[threading.current_thread().name] = preview_context()

    worker = threading.Thread(
        target=call_preview_hook, args=(Slow(),), kwargs={"caller": "inspector"}, name="w"
    )
    worker.start()
    worker.join()
    call_preview_hook(Slow(), caller="card")
    assert seen == {"w": "inspector", threading.current_thread().name: "card"}


class ImmediateDoc:
    def add_next_tick_callback(self, callback):
        callback()


def test_work_run_off_the_loop_is_marked_off_loop():
    delivered = threading.Event()
    results = []

    def work():
        return call_preview_hook(OffLoop(), caller="inspector")

    class OffLoop:
        def __flowdash_preview__(self):
            return (preview_context(), preview_off_loop())

    def then(result):
        results.append(result)
        delivered.set()

    run_off_loop(work, then, ImmediateDoc())
    assert delivered.wait(5)
    assert results == [("inspector", True)]
    assert preview_off_loop() is False


def test_the_card_pop_out_asks_the_hook_as_the_popout(editor):
    seen = []

    class PopOut:
        def __flowdash_preview__(self, output=None):
            seen.append((preview_context(), preview_off_loop()))
            return "text"

    ops = DashboardOps(editor)
    ops.add_node("T/number", name="base")
    instance = ops.instance_id("base")
    spec = editor._component_specs[editor._component_id_for_instance(instance)]
    state = editor._dataflow_graph.get_state(instance)
    assert node_preview_value(spec, state, PopOut())[1] == "text"
    assert seen == [("popout", False)]


# The app and its agent session


def test_app_exposes_its_session_objects(tmp_path, registry):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.auth import AuthConfig
    from panel_flowdash.component_library import normalize_components

    (tmp_path / "flowdash.yaml").write_text(textwrap.dedent("general: {}\n"), encoding="utf-8")
    app = FlowDashApp(
        registry=normalize_components(COMPONENTS),
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        include_builtin_components=False,
        notifications=False,
        auth_config=AuthConfig(default_allow=False),
    )
    assert app.editor is app._editor
    assert app.identity is app._identity
    assert app.agent_session is None
    assert app.default_allow is False
    assert app.settings_project() is app._settings_project()
    assert app.assistant_allowed() == app._assistant_still_allowed()


@pytest.fixture
def app(tmp_path, registry):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.component_library import normalize_components

    (tmp_path / "flowdash.yaml").write_text("general: {}\n", encoding="utf-8")
    app = FlowDashApp(
        registry=normalize_components(COMPONENTS),
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        include_builtin_components=False,
    )
    return app


class NotificationRecorder:
    def __init__(self):
        self.shown = []

    def warning(self, message, duration):
        self.shown.append(("warning", message, duration))


def test_notify_shows_the_message_in_the_notification_area(app, monkeypatch):
    import panel as pn

    area = NotificationRecorder()
    monkeypatch.setattr(pn.state, "_notification", area)
    app.notify("warning", "Saved elsewhere", duration=500)
    assert area.shown == [("warning", "Saved elsewhere", 500)]


def test_notify_without_a_notification_area_logs_the_message(app, monkeypatch, caplog):
    import panel as pn

    monkeypatch.setattr(pn.state, "_notification", None)
    with caplog.at_level("WARNING", logger="panel_flowdash"):
        app.notify("warning", "Saved elsewhere")
    assert "Saved elsewhere" in caplog.text


def test_notify_with_notifications_off_shows_nothing(app, monkeypatch, caplog):
    import panel as pn

    area = NotificationRecorder()
    monkeypatch.setattr(pn.state, "_notification", area)
    app.notifications = False
    with caplog.at_level("DEBUG", logger="panel_flowdash"):
        app.notify("warning", "Saved elsewhere")
    assert area.shown == [] and "Saved elsewhere" not in caplog.text


@pytest.mark.parametrize(
    "url, external, route",
    [
        ("https://example.com/a", "https://example.com/a", None),
        ("http://example.com", "http://example.com", None),
        ("/page?x=1", None, ("/page", "?x=1")),
        ("page/", None, ("/page", "")),
        ("javascript:alert(1)", None, ("/javascript:alert(1)", "")),
    ],
)
def test_navigate_opens_links_externally_and_routes_in_app(app, monkeypatch, url, external, route):
    from types import SimpleNamespace

    import panel as pn

    opened, routed = [], []
    monkeypatch.setattr(app, "_open_external_url", opened.append)
    monkeypatch.setattr(
        app, "_request_navigation", lambda path, search="", **kw: routed.append((path, search))
    )
    monkeypatch.setattr(pn.state, "_location", SimpleNamespace(pathname="/", search=""))
    app.navigate(url)
    assert opened == ([external] if external else [])
    assert routed == ([route] if route else [])


def test_agent_session_approval_policy_is_public(tmp_path, registry):
    pytest.importorskip("pydantic_ai")
    from pydantic_ai.models.test import TestModel

    from panel_flowdash.agent.assistant import create_agent
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.auth import AuthConfig
    from panel_flowdash.component_library import normalize_components

    app = FlowDashApp(
        registry=normalize_components(COMPONENTS),
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        include_builtin_components=False,
        notifications=False,
        auth_config=AuthConfig(),
        agent=create_agent(TestModel()),
        agent_sensitive_components=["T/number"],
    )
    session = app.agent_session
    assert session is app._agent_session
    policy = session.approval_policy()
    assert policy.requires_approval("add_node", {"component": "T/number"})
    assert not policy.requires_approval("add_node", {"component": "T/doubler"})
    assert not hasattr(session, "_approval_policy")


# Tiles


def test_tile_reads_where_a_node_is_shown():
    from panel_flowdash.agent import TilePlacement
    from tests._helpers.editors import _editor

    editor = _editor()
    editor.new_dashboard("Mine")
    ops = DashboardOps(editor)
    first, second = ops.add_node("T/number"), ops.add_node("T/doubler")
    assert ops.tile(first) == TilePlacement(area="grid", visible=False)
    ops.place_tile(second, visible=True, width=50, height=300)
    ops.place_tile(first, visible=True, after=second)
    assert ops.tile(second) == TilePlacement("grid", True, 50, 300, 300)
    assert ops.tile(first).visible
    assert ops.area_nodes("grid") == [second, first]
    assert ops.area_nodes("top") == ops.area_nodes("sidebar") == []
    with pytest.raises(OperationError, match="No area 'nowhere'"):
        ops.area_nodes("nowhere")
    with pytest.raises(OperationError, match="No node"):
        ops.tile("nope")
    editor.dispose()


# Settings: a "names" setting with options


GROUPS = {"Analysts": "analysts", "Finance": "finance", "Sales": "sales"}


def _choices(section):
    return dict(section.value or {})


@pytest.fixture
def choices_file(tmp_path, registry):
    register_section("access", _choices)
    path = tmp_path / "flowdash.yaml"
    path.write_text("access:\n  groups: [sales, analysts]\n", encoding="utf-8")
    return path


def _form(path, **params):
    from panel_flowdash.admin import Group, Setting, SettingsForm

    setting = Setting(
        "groups", "Who", kind="names", default=[], options=lambda: GROUPS, placeholder="Everyone"
    )
    return SettingsForm(load_project(path), "access", [Group("Access", [setting])], **params)


def test_names_with_options_are_a_choice_among_them(choices_file):
    form = _form(choices_file)
    widget = form.widget("groups")
    assert widget.options == GROUPS
    assert widget.placeholder == "Everyone"
    assert not getattr(widget, "_flowdash_parts", [])
    assert form.initial == {"groups": ["analysts", "sales"]}
    assert not form.dirty and form.changes() == {}


def test_names_with_options_keep_the_options_order(choices_file):
    form = _form(choices_file)
    form.widget("groups").value = ["sales", "analysts"]
    assert not form.dirty and form.changes() == {}
    form.widget("groups").value = ["sales", "finance", "analysts"]
    assert form.changes() == {"groups": ["analysts", "finance", "sales"]}
    assert form.save()
    assert load_project(choices_file).get("access") == {"groups": ["analysts", "finance", "sales"]}


def test_names_with_options_keep_a_name_that_is_not_one(choices_file):
    choices_file.write_text("access:\n  groups: [sales, retired]\n", encoding="utf-8")
    form = _form(choices_file)
    widget = form.widget("groups")
    assert widget.options == {**GROUPS, "retired": "retired"}
    assert form.initial == {"groups": ["sales", "retired"]}
    assert not form.dirty


def test_names_with_options_and_a_none_that_means_all(choices_file):
    from panel_flowdash.admin import Group, Setting, SettingsForm

    every = list(GROUPS.values())
    choices_file.write_text("access: {}\n", encoding="utf-8")
    setting = Setting("groups", "Who", kind="names", default=None, allow_none=True, options=GROUPS)

    def to_form(value):
        value = dict(value or {})
        return {**value, "groups": every if value.get("groups") is None else value["groups"]}

    def from_form(value):
        return {k: v for k, v in value.items() if not (k == "groups" and set(v) >= set(every))}

    form = SettingsForm(
        load_project(choices_file),
        "access",
        [Group("Access", [setting])],
        to_form=to_form,
        from_form=from_form,
    )
    assert form.widget("groups").value == every and not form.dirty
    form.widget("groups").value = ["sales"]
    assert form.save()
    assert load_project(choices_file).get("access") == {"groups": ["sales"]}
    form.widget("groups").value = list(reversed(every))
    assert form.save()
    assert load_project(choices_file).get("access") == {}


class _AdminApp:
    groups = GROUPS

    def _still_admin(self):
        return True


def test_names_with_options_from_the_app_keep_them_after_save_and_reset(choices_file):
    from panel_flowdash.admin import Group, Setting, SettingsForm, current_app, using_app

    calls = []

    def options():
        app = current_app()
        calls.append(app)
        return dict(app.groups) if app is not None else {}

    setting = Setting("groups", "Who", kind="names", default=[], options=options)
    with using_app(_AdminApp()):
        form = SettingsForm(load_project(choices_file), "access", [Group("Access", [setting])])
    widget = form.widget("groups")
    assert widget.options == GROUPS
    widget.value = ["sales", "finance", "analysts"]
    assert form.changes() == {"groups": ["analysts", "finance", "sales"]}
    assert form.save()
    assert widget.options == GROUPS
    widget.value = ["sales"]
    form.reset()
    assert widget.options == GROUPS
    assert widget.value == ["analysts", "finance", "sales"]
    assert len(calls) == 1 and calls[0] is not None


def test_names_without_options_still_take_typed_names(choices_file):
    from panel_flowdash.admin import Group, Setting, SettingsForm

    setting = Setting("groups", "Who", kind="names", default=[])
    form = SettingsForm(load_project(choices_file), "access", [Group("Access", [setting])])
    assert form.widget("groups")._flowdash_parts
    assert form.initial == {"groups": ["sales", "analysts"]}


# The public surface

REFERENCE = Path(__file__).parent.parent / "docs" / "reference" / "api"
PACKAGES = ("admin", "agent", "command", "export", "ui")


def _documented_modules():
    return sorted(
        {
            match
            for page in REFERENCE.glob("*.md")
            for match in re.findall(r"^::: (panel_flowdash\.\w+)\s*$", page.read_text(), re.M)
        }
    )


def _needs_missing_extra(module, name):
    """Return whether *name* of *module* needs the agent extra and it is not installed."""
    if module != "panel_flowdash.agent" or importlib.util.find_spec("pydantic_ai") is not None:
        return False
    from panel_flowdash.agent import _AGENT_NAMES

    return name in _AGENT_NAMES


def _defined_names(module):
    """Return the names the source of *module* defines at the top level without a leading underscore."""
    tree = ast.parse(Path(importlib.util.find_spec(module).origin).read_text(encoding="utf-8"))
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            names.extend(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
    return [name for name in dict.fromkeys(names) if not name.startswith("_")]


@pytest.mark.parametrize("module", _documented_modules())
def test_every_exported_name_of_a_documented_module_resolves(module):
    mod = importlib.import_module(module)
    for name in getattr(mod, "__all__", []):
        if _needs_missing_extra(module, name):
            continue
        assert getattr(mod, name) is not None, f"{module}.{name}"


@pytest.mark.parametrize("module", _documented_modules())
def test_a_documented_module_without_all_exposes_what_it_defines(module):
    mod = importlib.import_module(module)
    if hasattr(mod, "__all__"):
        pytest.skip("lists its public names in __all__")
    names = _defined_names(module)
    assert names, module
    for name in names:
        assert hasattr(mod, name), f"{module}.{name}"


def test_the_docs_and_examples_import_only_public_names():
    root = Path(__file__).parent.parent
    private = re.compile(r"from panel_flowdash\.(admin|agent|ui|export|command)\.\w+ import")
    files = [*(root / "docs").rglob("*.md"), *(root / "examples").rglob("*.py")]
    found = [
        f"{path.relative_to(root)}: {match.group(0)}"
        for path in files
        if "generated" not in path.parts
        for match in private.finditer(path.read_text(encoding="utf-8"))
    ]
    assert not found


@pytest.mark.parametrize("package", PACKAGES)
def test_each_package_says_what_it_exports(package):
    mod = importlib.import_module(f"panel_flowdash.{package}")
    assert mod.__all__
    page = (REFERENCE / f"{package}.md").read_text()
    assert "show_submodules" not in page


@pytest.mark.parametrize(
    "module, names",
    [
        (
            "panel_flowdash.admin",
            [
                "caption",
                "cell",
                "chip",
                "heading",
                "known_principals",
                "project_admins",
                "show_admin_link",
                "using_app",
            ],
        ),
        (
            "panel_flowdash.agent",
            [
                "REFUSAL_PREFIXES",
                "TOOLS",
                "TilePlacement",
                "open_model",
                "own_name",
                "parse_models",
                "parse_yaml",
                "same_target",
            ],
        ),
        (
            "panel_flowdash.ui",
            [
                "BREAKPOINTS",
                "DataTable",
                "EDIT_COMPACT_BREAKPOINT",
                "ICON_ONLY_WHEN_COMPACT",
                "PREVIEW_KIND_KEY",
                "WIDTH",
                "chip",
                "escape_markdown",
                "icon_only_below",
                "page_column",
                "preview_kinds",
                "register_formatter",
                "style_chip",
                "used_by_icons",
                "what_breaks_markup",
                "what_breaks_pane",
            ],
        ),
        ("panel_flowdash.secret_store", ["INSTALL_HINT", "check_secret"]),
        ("panel_flowdash.command", ["server_base_url"]),
        (
            "panel_flowdash",
            [
                "ColumnMeta",
                "NarwhalsQueryable",
                "Predicate",
                "Queryable",
                "UnappliedFilter",
                "XarrayQueryable",
                "as_queryable",
                "is_queryable",
                "register_queryable_adapter",
            ],
        ),
        (
            "panel_flowdash.queryable",
            [
                "ColumnMeta",
                "NarwhalsQueryable",
                "Predicate",
                "Queryable",
                "UnappliedFilter",
                "XarrayQueryable",
                "as_queryable",
                "deliver_for_port",
                "deliver_inputs",
                "is_queryable",
                "queryable_dataset",
                "queryable_span",
                "register_queryable_adapter",
                "to_pandas_frame",
                "try_as_queryable",
            ],
        ),
    ],
)
def test_what_hosts_use_is_exported(module, names):
    mod = importlib.import_module(module)
    for name in names:
        assert name in mod.__all__, name
        if not _needs_missing_extra(module, name):
            assert getattr(mod, name) is not None, name


def test_the_ui_names_resolve_when_ui_is_imported_first():
    code = (
        "import panel_flowdash.ui as ui; "
        "from panel_flowdash.ui import icon_only_below, tile_layout; "
        "assert set(ui.preview_kinds()) >= {'value', 'table'}; "
        "assert set(ui.__all__) == set(ui._NAMES)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
