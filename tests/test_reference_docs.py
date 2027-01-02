"""The generated reference pages: everything they list must be documented in the code."""

import argparse
import importlib.util
import inspect
from pathlib import Path

import pytest

from panel_flowdash import ai, component_settings, database, mcp, permissions
from panel_flowdash.agent.yaml_format import dashboard_from_yaml, parse_yaml
from panel_flowdash.command import build_parser
from panel_flowdash.registry import register
from panel_flowdash.views.extensions import _OPTIONAL_VIEWS
from panel_flowdash.widgets import BUILTIN_COMPONENTS as _ALL_BUILTINS

# Optional extension views are built in only where their package is installed.
BUILTIN_COMPONENTS = {
    cid: c
    for cid, c in _ALL_BUILTINS.items()
    if cid not in {spec.component_id for spec in _OPTIONAL_VIEWS}
}

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "generate_reference.py"


@pytest.fixture(scope="module")
def reference():
    spec = importlib.util.spec_from_file_location("generate_reference", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _properties(schema, *path):
    for key in path:
        schema = schema[key]
    return set(schema["properties"])


def test_every_app_parameter_has_a_docstring(reference):
    missing = [name for name, p in reference.app_parameters().items() if not (p.doc or "").strip()]
    assert not missing, f"FlowDashApp parameters without a doc: {missing}"


def test_every_register_argument_is_documented(reference):
    documented = reference.numpy_parameters(register.__doc__)
    arguments = list(inspect.signature(register).parameters)
    assert list(documented) == arguments
    undescribed = [name for name, (_kind, text) in documented.items() if not text]
    assert not undescribed, f"register arguments without a description: {undescribed}"


def test_every_extension_point_and_its_members_have_docstrings(reference):
    missing = []
    for paths in reference.EXTENSION_POINTS.values():
        for path in paths:
            obj = reference.resolve(path)
            if not inspect.getdoc(obj):
                missing.append(path)
            if inspect.isclass(obj):
                for name, member in reference.public_members(obj):
                    target = member.fget if isinstance(member, property) else member
                    if not target.__doc__:
                        missing.append(f"{path}.{name}")
    assert not missing, f"Host hooks without a docstring: {missing}"


def test_hooks_are_the_callables_and_the_named_object_hooks(reference):
    hooks = reference.hook_parameters()
    assert {"data_chips", "suggest_questions", "agent_factory", "decision_provider"} <= set(hooks)
    renamed = set(reference.OBJECT_HOOKS) - set(reference.app_parameters())
    assert not renamed, f"OBJECT_HOOKS names no FlowDashApp parameter: {renamed}"


def test_every_builtin_section_describes_every_key(reference):
    sections = reference.builtin_sections()
    assert {"general", "theme", "ai", "permissions", "components", "mcp"} <= set(sections)
    for name, section in sections.items():
        assert section.schema, f"The {name!r} section has no schema."
        rows = list(reference.schema_rows(section.schema))
        assert rows, f"The {name!r} section's schema lists no keys."
        undescribed = [path for path, sub in rows if not sub.get("description")]
        assert not undescribed, f"{name}: keys without a description: {undescribed}"


def test_routing_rules_document_each_key_of_the_top_level_list(reference):
    rules = reference.builtin_sections()["store_routing"]
    assert {key for key, _ in reference.schema_rows(rules.schema)} == {
        "[].group",
        "[].store",
        "[].default",
    }


def test_section_schemas_list_the_keys_their_loaders_accept():
    assert _properties(ai.SCHEMA) == set(ai._TOP_KEYS)
    assert _properties(ai.SCHEMA, "properties", "providers", "additionalProperties") == set(
        ai._PROVIDER_KEYS
    )
    models = ai.SCHEMA["properties"]["models"]["items"]
    assert set(models["properties"]) == set(ai._MODEL_KEYS)
    assert set(models["properties"]["settings"]["properties"]) == set(ai.MODEL_SETTINGS)

    assert _properties(permissions.SCHEMA) == set(permissions.KEYS)
    assert _properties(permissions.SCHEMA, "properties", "entra_graph") == set(
        permissions.ENTRA_GRAPH_KEYS
    )
    assert _properties(database.SCHEMA) == set(database._KEYS)
    rules = permissions.SCHEMA["properties"]["approval_rules"]["items"]
    assert set(rules["properties"]) == set(permissions._RULE_KEYS)

    assert set(component_settings.SCHEMA["additionalProperties"]["properties"]) == set(
        component_settings.KEYS
    )

    assert _properties(mcp.SCHEMA) == set(mcp._TOP_KEYS)
    server = mcp.SCHEMA["properties"]["servers"]["additionalProperties"]
    assert set(server["properties"]) == set(mcp._HTTP_KEYS) | set(mcp._STDIO_KEYS)
    assert set(server["properties"]["access"]["properties"]) == set(mcp.ACCESS_KEYS)


def test_settings_schema_follows_the_settings(reference):
    from panel_flowdash.admin.sections import (
        GENERAL,
        GENERAL_SETTINGS,
        OLD_GENERAL_KEYS,
        THEME,
        THEME_SETTINGS,
    )

    assert set(GENERAL.schema["properties"]) == set(GENERAL_SETTINGS) | set(OLD_GENERAL_KEYS)
    assert set(THEME.schema["properties"]) == set(THEME_SETTINGS)
    explore = GENERAL.schema["properties"]["explore"]
    assert explore["default"] == GENERAL_SETTINGS["explore"].default
    assert set(explore["enum"]) == set(GENERAL_SETTINGS["explore"].resolved_options().values())
    for old, new in OLD_GENERAL_KEYS.items():
        schema = GENERAL.schema["properties"][old]
        assert schema["deprecated"] and "default" not in schema
        assert f"use `{new}`" in schema["description"]
    page = reference.project_schema_page()
    assert "| `general.edit_workspace` |" in page or "| `edit_workspace` |" in page
    assert "Deprecated; use `edit_canvas` instead." in page


def test_every_cli_option_has_help():
    def walk(parser, prefix):
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    yield from walk(sub, f"{prefix} {name}")
            elif not (action.help or "").strip():
                yield f"{prefix} {'/'.join(action.option_strings) or action.dest}"

    missing = list(walk(build_parser(), "flowdash"))
    assert not missing, f"Command line options without help: {missing}"


def test_generate_writes_every_page(reference, tmp_path):
    written = reference.generate(tmp_path)
    assert sorted(p.name for p in written) == sorted(reference.PAGES)
    parameters = (tmp_path / "app-parameters.md").read_text(encoding="utf-8")
    for name in reference.app_parameters():
        assert f"### `{name}`" in parameters
    schema = (tmp_path / "project-file-schema.md").read_text(encoding="utf-8")
    assert "`servers.<name>.transport`" in schema
    assert "`models[].fallback`" in schema
    assert "flowdash serve" in (tmp_path / "cli.md").read_text(encoding="utf-8")
    hooks = (tmp_path / "hooks.md").read_text(encoding="utf-8")
    assert "### `SourceRegistry`" in hooks
    assert "`__export__(ctx)`" in hooks
    components = (tmp_path / "components.md").read_text(encoding="utf-8")
    for component_id in BUILTIN_COMPONENTS:
        assert f"`component: {component_id}`" in components


def test_numpy_sections_become_markdown_lists(reference):
    text = reference.markdown(
        """Do a thing.

        Parameters
        ----------
        x : int
            The ``x`` to use,
            over two lines.
        """
    )
    assert "**Parameters**" in text
    assert "- `x` (int): The `x` to use,\n    over two lines." in text


@pytest.mark.parametrize("env", [{"FORCE_COLOR": "1"}, {"COLUMNS": "40"}])
def test_cli_page_ignores_the_terminal(reference, monkeypatch, env):
    for name in ("FORCE_COLOR", "NO_COLOR", "COLUMNS"):
        monkeypatch.delenv(name, raising=False)
    plain = reference.cli_page()
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    cli = reference.cli_page()
    assert "\x1b" not in cli
    assert cli == plain


def test_every_builtin_component_has_an_entry(reference):
    components = reference.builtin_components()
    assert set(components) == set(BUILTIN_COMPONENTS)
    missing = set(BUILTIN_COMPONENTS) - set(reference.COMPONENT_EXAMPLES)
    assert not missing, f"Built-in components without an example in COMPONENT_EXAMPLES: {missing}"
    stale = set(reference.COMPONENT_EXAMPLES) - set(BUILTIN_COMPONENTS)
    assert not stale, f"COMPONENT_EXAMPLES names no built-in component: {stale}"
    assert not set(reference.COMPONENT_GUIDES) - set(BUILTIN_COMPONENTS)
    groups = {component_id.split("/", 1)[0] for component_id in BUILTIN_COMPONENTS}
    assert groups <= set(reference.COMPONENT_GROUPS)


def test_every_builtin_port_and_config_field_is_described(reference):
    missing = []
    for component_id, (cls, spec) in reference.builtin_components().items():
        assert spec.description, f"{component_id} has no description."
        for port in [*spec.inputs, *spec.outputs]:
            if not reference.port_description(cls, port.name):
                missing.append(f"{component_id} port {port.name}")
        for field in spec.config:
            p = spec.config_state_class.param[field.name]
            if not reference.is_stored(p) and not (p.doc or "").strip():
                missing.append(f"{component_id} config {field.name}")
    assert not missing, f"Undocumented: {missing}"


@pytest.mark.parametrize("component_id", sorted(BUILTIN_COMPONENTS))
def test_component_example_is_valid_dashboard_yaml(reference, component_id):
    components = reference.builtin_components()
    text = "flowdash: 1\n" + reference.COMPONENT_EXAMPLES[component_id]
    dashboard_from_yaml(text)
    doc = parse_yaml(text)
    nodes = doc["nodes"]
    assert component_id in {node["component"] for node in nodes.values()}
    for name, node in nodes.items():
        if node["component"] not in components:
            continue
        spec = components[node["component"]][1]
        config = node.get("config") or {}
        unknown = set(config) - {f.name for f in spec.config}
        assert not unknown, f"{name}: no such config: {unknown}"
        if spec.config_state_class is None:
            continue
        params = spec.config_state_class.param
        stored = {key for key in config if reference.is_stored(params[key])}
        assert not stored, f"{name}: sets config FlowDash writes itself: {stored}"
        spec.config_state_class(**config)
    for edge in doc.get("edges") or []:
        for end, ports in (("from", "outputs"), ("to", "inputs")):
            node, port = edge[end].split(".", 1)
            assert node in nodes, edge
            component = nodes[node]["component"]
            if component in components:
                names = {p.name for p in getattr(components[component][1], ports)}
                assert port in names, f"{component} has no {ports[:-1]} {port!r}"


def test_inline_edited_config_is_listed_but_stored_config_is_not(reference):
    page = reference.components_page()
    notes = page.split("{#text-notes}", 1)[1].split("\n### ", 1)[0]
    assert "| `text` |" in notes
    assert "also stores" not in notes
    gate = page.split("{#models-gate}", 1)[1].split("\n### ", 1)[0]
    assert "| `reviews` |" not in gate
    assert "also stores `reviews`" in gate


def test_multiple_input_is_marked(reference):
    page = reference.components_page()
    any_of = page.split("{#models-any-of}", 1)[1].split("\n### ", 1)[0]
    assert "| `values` | list (multiple) |" in any_of
