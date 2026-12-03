"""``register`` exposes its record while a class factory builds the class."""

import importlib
import sys
import textwrap

import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.registry import PanelAppMetadata, RegistryEntry


def make_chart(spec):
    """A small class factory, as an embedder writes one, building a component from a spec."""
    registration = register(page=False, component=True, title=spec["title"], tags=["view"])
    record = registration.record
    if not spec.get("columns"):
        raise ValueError(f"{record.title}: declares no columns to plot.")
    namespace = {
        "__doc__": f"{record.title}, tagged {', '.join(record.tags)}.",
        "__panel__": lambda self: None,
        **{column: param.String() for column in spec["columns"]},
    }
    return registration(type(spec["name"], (Viewer,), namespace))


class TestRecord:
    def test_the_record_is_readable_before_the_class_exists(self):
        registration = register(component=True, title="Sales chart", tags=["view"])
        assert isinstance(registration.record, PanelAppMetadata)
        assert registration.record.title == "Sales chart"
        assert registration.record.tags == ["view"]

    def test_applying_it_attaches_the_same_record(self):
        registration = register(page=False, component=True, title="Sales chart")
        chart = registration(type("C0", (Viewer,), {"__panel__": lambda self: None}))
        assert PanelAppMetadata.from_app(chart) is registration.record

    def test_a_factory_reads_the_record_while_it_builds_the_class(self):
        chart = make_chart({"name": "C1", "title": "Sales chart", "columns": ["region"]})
        assert PanelAppMetadata.from_app(chart).title == "Sales chart"
        assert chart.__doc__ == "Sales chart, tagged view."
        assert RegistryEntry.from_app(chart).title == "Sales chart"

    def test_the_decorator_still_returns_what_it_decorates(self):
        @register(title="Plain")
        def app():
            return "x"

        assert app() == "x"
        assert PanelAppMetadata.is_registered(app)


class TestRefusalsUseTheTitle:
    def test_a_factory_refuses_a_bad_declaration_at_import_naming_the_title(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "embedder_charts.py").write_text(
            textwrap.dedent(
                """
                from tests.test_register_record import make_chart

                Revenue = make_chart({"name": "C2", "title": "Revenue by region", "columns": []})
                """
            )
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.delitem(sys.modules, "embedder_charts", raising=False)
        with pytest.raises(ValueError, match=r"^Revenue by region: declares no columns"):
            importlib.import_module("embedder_charts")

    def test_a_refused_component_class_is_named_by_its_title(self):
        registration = register(page=False, component=True, title="Revenue by region")
        cls = type("C3", (param.Parameterized,), {})
        with pytest.raises(
            TypeError, match=r"^Revenue by region: this is a param.Parameterized"
        ) as info:
            registration(cls)
        assert "C3" not in str(info.value)

    def test_a_hand_attached_component_is_named_by_its_title(self):
        cls = type("C5", (param.Parameterized,), {})
        cls.__panel_app_metadata__ = {"component": True, "title": "Revenue by region"}
        with pytest.raises(TypeError, match=r"^Revenue by region: this is a param.Parameterized"):
            RegistryEntry.from_app(cls)

    def test_a_refused_argument_is_named_by_the_title(self):
        with pytest.raises(TypeError, match=r"^Revenue by region: framed must be"):
            register(title="Revenue by region", framed="yes")

    def test_without_a_title_the_class_name_is_used(self):
        with pytest.raises(TypeError, match=r"^C4 is a param.Parameterized"):
            register(page=False, component=True)(type("C4", (param.Parameterized,), {}))
        with pytest.raises(TypeError, match=r"^framed must be"):
            register(framed="yes")
