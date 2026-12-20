"""Names, outputs and error text reach Typography and Alert components as literal text.

``pn.ui.Typography`` and ``pn.ui.Alert`` render Markdown with raw HTML and MathJax, so
each of these strings, which a dashboard editor, a data source, a model or an IdP
controls, must arrive escaped.
"""

import html
import re

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer
from panel_agents import RunState

from panel_flowdash import editor as editor_module, register
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import Identity
from panel_flowdash.comments import Comments, Rights
from panel_flowdash.editor import FlowDash
from panel_flowdash.explore import _escaped_note
from panel_flowdash.failure_overlay import _sentence
from panel_flowdash.projection import EmbedAndProject
from panel_flowdash.spec_settings import SpecSetting, SpecTextError
from panel_flowdash.ui.approval import ChatApprovalCard
from panel_flowdash.ui.comments import CommentsPanel
from panel_flowdash.ui.input_editor import LiteralEditor
from panel_flowdash.ui.node_preview import PREVIEW_KIND_KEY
from panel_flowdash.ui.number_widgets import ThresholdsInput
from panel_flowdash.ui.spec_field import SpecEditor

from .test_chat_approval import _ask

PAYLOAD = r"Q3 <img src=x onerror=alert(1)> *draft* $$x$$ \(\href{javascript:alert(1)}{x}\)"
_TEX = re.compile(r"\$\$|\\\(|\\\[|\\begin\{")


def _rendered(pane) -> str:
    """The HTML the browser inserts for *pane*, after the one decode its model applies."""
    if isinstance(pane, pn.ui.Alert):
        sent = pane._process_param_change({"object": pane.object})["object"]
    else:
        sent = pane._transform_object(pane.object)["object"]
    return html.unescape(sent)


def _shown(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", markup)).split())


def _assert_literal(*viewables, text=PAYLOAD):
    """Every Typography and Alert in *viewables* is free of markup and math, and one shows *text*."""
    panes = [
        pane
        for viewable in viewables
        for pane in pn.panel(viewable).select(
            lambda obj: isinstance(obj, (pn.ui.Typography, pn.ui.Alert))
        )
    ]
    rendered = [_rendered(pane) for pane in panes if isinstance(pane.object, str)]
    for markup in rendered:
        assert "<img" not in markup, markup
        assert "<em>" not in markup, markup
        assert not _TEX.search(markup), markup
    shown = [_shown(markup) for markup in rendered]
    assert any(" ".join(text.split()) in s for s in shown), shown


@register(page=False, component=True, title="Source")
class Source(Viewer):
    @param.output(param.String)
    def text(self):
        return PAYLOAD

    def __panel__(self):
        return "source"


NODE = "Escape/source"


@pytest.fixture
def editor():
    editor = FlowDash({NODE: Source}, notifications=False, include_builtin_components=False)
    yield editor
    editor.dispose()


def test_card_popout_caption_is_literal(editor, monkeypatch):
    shown = []
    monkeypatch.setattr(editor_module, "open_dialog", lambda title, body, **kw: shown.append(body))
    node = editor.add_component(NODE)
    value = {PREVIEW_KIND_KEY: "kpi", "value": 1, "caption": PAYLOAD}
    editor._show_card_popout(node, editor._component_specs[NODE], ("text", value))
    (body,) = shown
    _assert_literal(body[0])


def test_projection_error_summary_is_literal():
    view = EmbedAndProject(data=pd.DataFrame({"id": [1, 2], "x": [1.0, 2.0]}), row_key=PAYLOAD)
    assert PAYLOAD in view._summary()
    _assert_literal(view.__panel__())


def test_unreadable_kpi_threshold_is_literal():
    widget = ThresholdsInput(value=[PAYLOAD])
    _assert_literal(widget._composite, text=repr(PAYLOAD))


def test_kpi_threshold_label_is_literal():
    widget = ThresholdsInput(label="Limits")
    widget.label = PAYLOAD
    _assert_literal(widget._composite)


def test_explore_card_note_names_nodes_literally():
    note = pn.ui.Typography()
    note.param.update(**_escaped_note({"object": f"{PAYLOAD} changed.", "visible": True}))
    _assert_literal(note)


def test_failure_overlay_names_sources_literally():
    note = pn.ui.Typography(_sentence([PAYLOAD, "Other"]))
    _assert_literal(note)
    assert "<strong>" in _rendered(note)


def test_transform_offer_names_nodes_and_values_literally(editor, monkeypatch):
    from .test_transform_offer import COMPONENTS, _drop

    offering = FlowDash(
        COMPONENTS, notifications=False, include_builtin_components=False, history_coalesce=0
    )
    try:
        offering.new_dashboard("Mine")
        rows = offering.add_component("D/rows", instance_id="rows")
        total = offering.add_component("D/total", instance_id="total")
        monkeypatch.setattr(offering, "_instance_title", lambda node_id: PAYLOAD)
        _drop(offering, rows, "rows", total, "value")
        offer = offering._transform_offer
        _assert_literal(offer._message)
        offer._refuse(PAYLOAD)
        _assert_literal(offer._result)
    finally:
        offering.dispose()


def test_comments_show_people_and_anchors_literally(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = MemoryAssetStore()
    model = store.create_asset(PAYLOAD, "Sales")
    service = Comments(store, Identity(user=PAYLOAD), rights=lambda m: Rights(True, True, True))
    anchor = {"kind": "node", "id": "revenue", "label": PAYLOAD}
    service.add(model.asset_id, "Is this net?", anchor=anchor)
    panel = CommentsPanel(service, anchor_label=lambda anchor: (anchor or {}).get("label", ""))
    panel.asset_id = model.asset_id
    panel.refresh()
    _assert_literal(panel._threads)
    (thread,) = service.threads(model.asset_id)
    panel._start_reply(thread)
    _assert_literal(panel._context)
    service.resolve(model.asset_id, thread.id)
    panel.show_resolved = True
    panel.refresh()
    _assert_literal(panel._threads)
    panel.scope = anchor
    panel.refresh()
    _assert_literal(panel._scope_text)


def test_approval_card_names_the_asker_and_server_literally():
    state = RunState(flush_interval=0)
    _ask(state)
    card = ChatApprovalCard(
        request=state.approvals["c1"], state=state, asked_by=PAYLOAD, you="alice"
    )
    _assert_literal(card._note)


def test_spec_editor_labels_and_errors_are_literal(monkeypatch):
    setting = SpecSetting("mark", label=PAYLOAD, widget="text", group=PAYLOAD)
    field = SpecEditor(value={"mark": "bar"}, settings=[setting], label=PAYLOAD)
    _assert_literal(field._label)
    _assert_literal(field.form)
    field.label = PAYLOAD + " again"
    _assert_literal(field._label, text=PAYLOAD + " again")

    def refuse(text):
        raise SpecTextError(PAYLOAD)

    monkeypatch.setattr(field, "_parse", refuse)
    assert not field._apply_text("mark: bar")
    _assert_literal(field.status)


def test_literal_editor_refusal_is_literal():
    from panel_flowdash.component_spec import InputPort

    editor = LiteralEditor(InputPort(name="count", type="Number"), None, False, lambda value: None)
    editor._refuse(PAYLOAD)
    _assert_literal(editor._error)
