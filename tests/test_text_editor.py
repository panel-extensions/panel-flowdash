"""Tests of FlowDash's one Markdown text editor."""

import re

import pytest
from panel_mde import MarkdownEditor

from panel_flowdash.ui.text_editor import TextEditor, render_markdown_html


def _press(editor: TextEditor, name: str, value: str):
    """Press a bound key in the browser: the engine commits *value* and calls the key's callbacks."""
    key = {"submit": "Mod-Enter", "cancel": "Escape"}[name]
    editor.engine.value = value
    editor.engine._handle_msg(
        {"kind": "key", "name": name, "key": key, "value": value, "line": 0, "ch": len(value)}
    )


class TestTextEditor:
    def test_an_open_editor_is_a_compact_markdown_editor(self):
        editor = TextEditor(value="Hi", placeholder="Say something", toolbar=["bold", "list"])
        engine = editor.engine
        assert isinstance(engine, MarkdownEditor)
        assert engine.compact and not engine.on_keyup and not engine.lazy
        assert engine.toolbar == ["bold", "unordered-list"]
        assert engine.shortcuts == {"Mod-Enter": "submit", "Escape": "cancel"}
        assert (engine.value, engine.placeholder) == ("Hi", "Say something")

    def test_unknown_toolbar_actions_are_refused(self):
        with pytest.raises(ValueError, match="Unknown toolbar actions"):
            TextEditor(toolbar=["bold", "image"])

    def test_typing_and_committing(self):
        editor = TextEditor(value="a")
        editor.engine.value_input = "ab"
        assert (editor.value, editor.value_input) == ("a", "ab")
        editor.engine.value = "ab"
        assert (editor.value, editor.value_input) == ("ab", "ab")

    def test_a_value_set_from_python_reaches_the_engine(self):
        editor = TextEditor(value="a")
        editor.value = "b"
        assert (editor.engine.value, editor.value_input) == ("b", "b")

    def test_mod_enter_submits_and_escape_cancels(self):
        submitted, cancelled = [], []
        editor = TextEditor(on_submit=submitted.append, on_cancel=cancelled.append)
        _press(editor, "submit", "Posted")
        assert submitted == ["Posted"] and editor.value == "Posted"
        _press(editor, "cancel", "Dropped")
        assert cancelled == ["Dropped"]

    def test_disabled_reaches_the_engine(self):
        editor = TextEditor()
        editor.disabled = True
        assert editor.engine.disabled

    def test_clear_empties_the_typed_text(self):
        editor = TextEditor()
        editor.engine.value_input = "draft"
        editor.clear()
        assert (editor.value, editor.value_input, editor.engine.value_input) == ("", "", "")

    def test_insert_without_engine_support_appends(self):
        editor = TextEditor(value="Total")
        editor.insert("{{ a.b }}")
        assert editor.value == "Total {{ a.b }}" == editor.engine.value

    def test_insert_uses_the_engine_when_it_can(self, monkeypatch):
        editor = TextEditor(value="Total")
        inserted = []
        monkeypatch.setattr(editor.engine, "insert", inserted.append, raising=False)
        editor.insert("@ana ")
        assert inserted == ["@ana "]


class TestInlineTextEditor:
    def test_the_engine_is_created_on_first_open(self):
        editor = TextEditor(value="**Hi**", html="<p><strong>Hi</strong></p>", inline=True)
        assert editor.engine is None
        assert editor._layout.objects == [editor._view]
        assert editor._view.html == "<p><strong>Hi</strong></p>"

        editor.open()
        assert editor.active and editor.engine.autofocus
        assert editor._layout.objects == [editor.engine]
        assert editor.engine.value == "**Hi**"

        editor.close()
        assert not editor.active
        assert editor._layout.objects == [editor._view]

    def test_closing_commits_what_was_typed(self):
        commits = []
        editor = TextEditor(value="a", inline=True)
        editor.param.watch(lambda e: commits.append(e.new), "value")
        editor.open()
        editor.engine.value_input = "ab"
        editor.close()
        assert commits == ["ab"]
        assert editor.engine.value == "ab"

    def test_keys_commit_and_close(self):
        submitted = []
        editor = TextEditor(value="a", inline=True, on_submit=submitted.append)
        editor.open()
        _press(editor, "submit", "done")
        assert not editor.active and editor.value == "done" and submitted == ["done"]
        editor.open()
        _press(editor, "cancel", "again")
        assert not editor.active and editor.value == "again"

    def test_a_disabled_editor_does_not_open(self):
        editor = TextEditor(inline=True, disabled=True)
        editor.open()
        assert not editor.active and editor.engine is None
        assert not editor._view.editable

    def test_disabling_closes_it(self):
        editor = TextEditor(inline=True)
        editor.open()
        editor.disabled = True
        assert not editor.active

    def test_a_value_set_while_open_keeps_the_engine(self):
        editor = TextEditor(value="a", inline=True)
        editor.open()
        engine = editor.engine
        editor.value = "a and more"
        assert editor.engine is engine and engine.value == "a and more"

    def test_the_rendered_view_opens_on_its_message(self):
        editor = TextEditor(inline=True)
        editor._view._handle_msg({"open": True})
        assert editor.active


class TestRenderMarkdownHtml:
    def test_raw_html_is_text(self):
        assert render_markdown_html("<b>x</b>") == "<p>&lt;b&gt;x&lt;/b&gt;</p>\n"

    def test_images_only_when_asked(self):
        assert render_markdown_html("![a <b>](https://x.test/a.png)") == "<p>a &lt;b&gt;</p>\n"
        assert "<img" in render_markdown_html("![a](/files/a.png)", images=True)
        # Another site's image could carry what the text says in its URL: it is a link.
        shown = render_markdown_html("![a](https://x.test/a.png)", images=True)
        assert "<img" not in shown and 'href="https://x.test/a.png"' in shown

    def test_unsafe_links_stay_text(self):
        for url in ("javascript:alert(1)", "vbscript:x", "data:text/html,x"):
            assert "<a" not in render_markdown_html(f"[x]({url})")

    def test_highlight_skips_code(self):
        shown = render_markdown_html(
            "hi @ana and `@bo`", highlight=(re.compile(r"@\w+"), "mention")
        )
        assert shown == '<p>hi <span class="mention">@ana</span> and <code>@bo</code></p>\n'

    def test_highlighted_text_is_still_escaped(self):
        shown = render_markdown_html("<i>@ana</i>", highlight=(re.compile(r"@\w+"), "m"))
        assert shown == '<p>&lt;i&gt;<span class="m">@ana</span>&lt;/i&gt;</p>\n'


def test_opening_an_inline_editor_closes_the_open_one():
    first = TextEditor(value="a", inline=True)
    second = TextEditor(value="b", inline=True)
    first.open()
    first.engine.value_input = "a typed"
    second.open()
    assert second.active and not first.active
    assert first.value == "a typed"
    second.close()
    first.open()
    assert first.active and not second.active
    first.close()
