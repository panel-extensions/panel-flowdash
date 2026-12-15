"""Unit tests for the shared dialog and menu builders."""

import panel as pn
import panel_material_ui as pmui

from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.dialogs import (
    DIALOG_SIZES,
    PRIMARY_CLASS,
    DialogFocus,
    _single_line_fields,
    cancel_button,
    dialog_actions,
    dialog_content,
    make_dialog,
    primary_button,
)
from panel_flowdash.ui.menus import menu_button, menu_stylesheets, with_danger_last


class TestMakeDialog:
    def test_sizes_map_to_fixed_widths(self):
        for size, option in DIALOG_SIZES.items():
            dialog = make_dialog("body", title="T", size=size)
            assert dialog.width_option == option
            assert dialog.sizing_mode == "stretch_width"

    def test_shares_the_chrome(self):
        dialog = make_dialog("body", title="Rename dashboard")
        assert dialog.show_close_button
        assert dialog.close_on_escape
        assert not dialog.close_on_click
        assert not dialog.open

    def test_cancel_sits_left_of_the_primary_action(self):
        cancel, create = cancel_button(), primary_button("Create report")
        dialog = make_dialog("body", title="T", primary=create, cancel=cancel)
        assert dialog.actions == [cancel, create]

    def test_extra_actions_go_left_after_a_spacer(self):
        back, cancel, save = pmui.Button(label="Back"), cancel_button(), primary_button("Save")
        actions = dialog_actions(save, cancel, extra=[back])
        assert actions[0] is back
        assert isinstance(actions[1], pn.layout.HSpacer)
        assert actions[2:] == [cancel, save]

    def test_destructive_primary_is_red(self):
        button = primary_button("Delete dashboard", destructive=True)
        assert button.color == "error"
        assert PRIMARY_CLASS in button.css_classes
        assert primary_button("Save").color == "primary"

    def test_content_is_flush_with_the_title(self):
        text = pmui.Typography("Hello", margin=(4, 10, 8, 10))
        dialog = make_dialog(text, title="T")
        body = dialog_content(dialog)
        assert body.margin == (0, 10)
        assert text.margin == (4, 0, 8, 0)

    def test_opening_bumps_the_focus_helper(self):
        dialog = make_dialog(pmui.TextInput(label="Name"), title="T")
        focus = next(obj for obj in dialog.objects if isinstance(obj, DialogFocus))
        dialog.open = True
        dialog.open = False
        dialog.open = True
        assert focus.opened == 2

    def test_enter_in_a_field_runs_the_primary_action(self):
        name = pmui.TextInput(label="Name")
        create = primary_button("Create report")
        clicks = []
        create.on_click(clicks.append)
        make_dialog(pn.Column(name), title="T", primary=create)
        name.param.trigger("enter_pressed")
        assert len(clicks) == 1

    def test_enter_does_nothing_while_the_primary_action_is_disabled(self):
        name = pmui.TextInput(label="Name")
        create = primary_button("Create report", disabled=True)
        clicks = []
        create.on_click(clicks.append)
        make_dialog(name, title="T", primary=create)
        name.param.trigger("enter_pressed")
        assert clicks == []

    def test_enter_commits_the_typed_text_before_the_primary_action_runs(self):
        name = pmui.TextInput(label="Name", value="old")
        create = primary_button("Create")
        seen = []
        create.on_click(lambda _event: seen.append(name.value))
        make_dialog(name, title="T", primary=create)
        name._process_events({"value_input": "new"})
        name.param.trigger("enter_pressed")
        assert seen == ["new"]

    def test_enter_commits_a_password_nested_in_rows(self):
        password = pmui.PasswordInput(label="Password", value="")
        create = primary_button("Save")
        seen = []
        create.on_click(lambda _event: seen.append(password.value))
        make_dialog(pn.Column(pn.Row(password)), title="T", primary=create)
        password._process_events({"value_input": "secret"})
        password.param.trigger("enter_pressed")
        assert seen == ["secret"]

    def test_enter_leaves_a_parsed_field_value_alone(self):
        field = pmui.LiteralInput(value=3)
        create = primary_button("Save")
        make_dialog(field, title="T", primary=create)
        field._process_events({"value_input": "not parsed"})
        field.param.trigger("enter_pressed")
        assert field.value == 3

    def test_enter_in_a_text_area_adds_a_line(self):
        note = pmui.TextAreaInput(label="Note")
        send = primary_button("Send feedback")
        clicks = []
        send.on_click(clicks.append)
        make_dialog(note, title="T", primary=send)
        assert list(_single_line_fields([note])) == []


class TestMenus:
    def test_menu_button_gets_the_shared_stylesheet(self):
        menu = menu_button(label="", items=[], stylesheets=[".x {}"])
        assert menu.stylesheets == [*menu_stylesheets(), ".x {}"]

    def test_danger_last(self):
        assert menu_stylesheets() == [stylesheet("menus")]
        assert menu_stylesheets(danger_last=True) == [
            stylesheet("menus"),
            stylesheet("menu-danger"),
        ]

    def test_a_divider_goes_before_the_destructive_entry(self):
        a, b, delete = {"label": "A"}, {"label": "B"}, {"label": "Delete"}
        assert with_danger_last([a, b, delete]) == [a, b, None, delete]
        assert with_danger_last([a, None, delete]) == [a, None, delete]
        assert with_danger_last([delete]) == [delete]


def test_footer_buttons_line_up_with_the_content():
    test = pmui.Button(label="Test", margin=0)
    cancel, save = cancel_button(margin=0), primary_button("Save key", margin=0)
    make_dialog("body", title="Replace the key", primary=save, cancel=cancel, extra=[test])
    assert {button.margin for button in (test, cancel, save)} == {(5, 10)}
