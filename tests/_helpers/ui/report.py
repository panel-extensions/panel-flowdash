from panel_flowdash import FlowDash

DOC = """\
flowdash: 1
title: Plant
turns:
- {id: t1, actor: agent, at: '2026-11-20T10:00:00Z', run: r1, question: 'How much does the plant make?'}
- {id: t2, status: pending, question: 'Which month was the best?'}
groups:
  output: {label: Plant output}
nodes:
  level: {component: Widgets/Slider, config: {label: Level, default_value: 40}, position: [0, 0]}
  output:
    component: Widgets/KPI
    config: {label: Output, suffix: ' MW'}
    origin: t1
    group: output
    position: [300, 0]
edges:
- {from: level.selected, to: output.value}
layout:
  tiles:
  - {node: level}
  - {node: output}
"""


REPORT = """\
report:
  title: Plant review
  blocks:
  - heading: Summary
  - text: The plant runs at {{ level.selected }} today.
  - turn: t1
  - turn: t2
"""


def _editor(report=True):
    editor = FlowDash({}, notifications=False, editable=False)
    editor.import_dashboard(DOC + (REPORT if report else ""))
    return editor


def _report(page):
    return page.locator(".flowdash-report")
