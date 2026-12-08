"""Tests for the literal value editor's layout in the inspector."""

import pytest

from panel_flowdash.component_spec import InputPort
from panel_flowdash.config_choices import Choices
from panel_flowdash.ui.input_editor import LiteralEditor
from panel_flowdash.ui.tokens import m


@pytest.mark.parametrize(
    "port, choices",
    [
        (InputPort(name="count", type="Number"), None),
        (InputPort(name="name", type="str"), None),
        (InputPort(name="name", type="str"), Choices(["a", "b"])),
    ],
)
def test_every_kind_of_field_sits_at_the_inset_of_its_error(port, choices):
    editor = LiteralEditor(port, None, False, lambda value: None, choices=choices)
    (form,) = editor._form.objects
    fields = [w for n, w in getattr(form, "_widgets", {}).items() if n != "_title"] or [form]
    assert fields
    assert {w.margin for w in fields} == {m(2, 3)}
    assert editor._error.margin[3] == m(2, 3)[3]
