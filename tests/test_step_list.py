from panel_flowdash.ui.step_list import StepList


def _view():
    view = StepList()
    events = []
    view.on_toggle(lambda opened: events.append(("toggle", opened)))
    view.on_action(lambda kind, msg: events.append((kind, msg)))
    return view, events


def test_messages_reach_their_callbacks():
    view, events = _view()

    view._handle_msg({"type": "toggle", "open": True})
    view._handle_msg({"type": "sql", "step": "c1"})
    view._handle_msg({"type": "trace"})
    view._handle_msg({"type": "notice", "notice": 0, "action": 1, "item": None})

    assert events == [
        ("toggle", True),
        ("sql", {"type": "sql", "step": "c1"}),
        ("trace", {"type": "trace"}),
        ("notice", {"type": "notice", "notice": 0, "action": 1, "item": None}),
    ]


def test_unknown_messages_are_ignored():
    view, events = _view()

    view._handle_msg({"type": "copy"})
    view._handle_msg("toggle")

    assert events == []


def test_it_stretches_and_has_no_margin_by_default():
    view = StepList()

    assert view.sizing_mode == "stretch_width"
    assert view.margin == 0


def test_the_bundle_leaves_react_and_material_ui_out():
    bundle = StepList._bundle.read_text(encoding="utf-8")

    assert len(bundle) < 30_000
    assert "useSyncExternalStore" not in bundle
    assert 'from"react"' in bundle.replace(" ", "")
