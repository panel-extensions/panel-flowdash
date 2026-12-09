const STYLE = `
.fd-ace-error { position: absolute; border-bottom: 2px wavy var(--mui-palette-error-main, #d32f2f); }
.fd-ace-widget-row { box-sizing: border-box; padding: 2px 8px 4px 0; }
.fd-ace-widget {
  display: flex; align-items: flex-start; gap: 8px; min-width: 0;
  padding: var(--fd-space-3, 8px) var(--fd-space-4, 12px); border-left: 3px solid var(--mui-palette-error-main, #d32f2f);
  background: rgba(211, 47, 47, 0.08); border-radius: 0 4px 4px 0;
  font: var(--fd-text-sm, 0.75rem)/1.45 var(--mui-typography-fontFamily, sans-serif); white-space: pre-wrap;
  color: var(--mui-palette-text-primary, inherit);
}
.fd-ace-widget span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.fd-ace-widget button {
  border: none; background: none; cursor: pointer; padding: 0; font: inherit;
  color: var(--mui-palette-primary-text, var(--mui-palette-primary-main, #1976d2)); white-space: nowrap;
}
`

function editorsUnder(root, found = []) {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList.contains("ace_editor") && el.env && el.env.editor) {
      found.push([root.host, el.env.editor, el])
    }
    if (el.shadowRoot) editorsUnder(el.shadowRoot, found)
  }
  return found
}

// The undo history of an editor that is rendered again elsewhere on the page, e.g. the
// code panel moving between the canvas and the sidecar, by its target class.
const HISTORY = new Map()

function find(model) {
  return editorsUnder(document).find(
    ([host]) => host && host.classList.contains(model.target_class)
  )
}

export function render({ el, model }) {
  let editor = null
  let markers = []
  let widgets = []
  // Ace measures a line widget once, before it is given the editor's width, and the
  // message wraps when the editor narrows: measure it again whenever its height changes.
  const resized = new ResizeObserver((entries) => {
    const manager = editor && editor.session.widgetManager
    for (const entry of entries) {
      const widget = widgets.find((w) => w.el === entry.target)
      if (manager && widget && widget.el.offsetHeight !== widget.h) {
        manager.onWidgetChanged(widget)
      }
    }
  })

  function position() {
    const pos = editor.getCursorPosition()
    el.textContent = `Ln ${pos.row + 1}, Col ${pos.column + 1}`
  }

  function clear() {
    const session = editor.session
    for (const id of markers) session.removeMarker(id)
    resized.disconnect()
    if (session.widgetManager) {
      for (const w of widgets) session.widgetManager.removeLineWidget(w)
    }
    markers = []
    widgets = []
  }

  function diagnose() {
    clear()
    const session = editor.session
    const Range = window.ace.require("ace/range").Range
    if (!session.widgetManager) {
      const LineWidgets = window.ace.require("ace/line_widgets").LineWidgets
      session.widgetManager = new LineWidgets(session)
      session.widgetManager.attach(editor)
    }
    const rows = session.getLength()
    for (const d of model.diagnostics) {
      const row = Math.min(Math.max(d.row || 0, 0), rows - 1)
      const line = session.getLine(row)
      if (d.column != null) {
        const start = Math.min(d.column, line.length)
        let end = d.end_column != null ? d.end_column : start + 1
        if (end <= start) { end = start + 1 }
        const range = new Range(row, start, row, Math.min(end, Math.max(line.length, start + 1)))
        markers.push(session.addMarker(range, "fd-ace-error", "text", true))
      }
      const box = document.createElement("div")
      box.className = "fd-ace-widget fd-code-diagnostic"
      const text = document.createElement("span")
      text.textContent = d.text
      box.appendChild(text)
      if (d.suggestion && d.column != null) {
        const fix = document.createElement("button")
        fix.className = "fd-code-fix"
        fix.textContent = `Use ${d.suggestion}`
        fix.addEventListener("click", () => {
          const end = d.end_column != null ? d.end_column : d.column + 1
          session.replace(new Range(row, d.column, row, end), d.suggestion)
          editor.focus()
        })
        box.appendChild(fix)
      }
      // The widget's margins are padding of its row, so the space Ace reserves includes them.
      const slot = document.createElement("div")
      slot.className = "fd-ace-widget-row"
      slot.appendChild(box)
      const widget = {row, fixedWidth: true, coverGutter: false, el: slot}
      session.widgetManager.addLineWidget(widget)
      widgets.push(widget)
      resized.observe(slot)
    }
  }

  function complete() {
    const tools = window.ace.require("ace/ext/language_tools")
    const words = {
      identifierRegexps: [/[a-zA-Z_0-9$\u00A2-\u2000\u2070-\uFFFF]/],
      getCompletions: (_ed, _session, _pos, _prefix, callback) => {
        callback(null, model.completions.map(c => ({
          caption: c.value, value: c.value, meta: c.meta || "", score: 1000
        })))
      }
    }
    // Not the text completer, which offers every number and word typed so far.
    editor.completers = [words, tools.keyWordCompleter].filter(c => c)
  }

  function attach(tries = 0) {
    const found = find(model)
    if (!found) {
      if (tries < 150) { setTimeout(() => attach(tries + 1), 100) }
      return
    }
    editor = found[1]
    const root = found[2].getRootNode()
    if (root && !root.querySelector("style.fd-ace-tools")) {
      const style = document.createElement("style")
      style.className = "fd-ace-tools"
      style.textContent = STYLE
      ;(root.head || root).appendChild(style)
    }
    try { editor.setOptions({enableLiveAutocompletion: true}) } catch (e) { console.warn(e) }
    // scroll_margin is read once here, so it is fixed when the editor is attached.
    if (model.scroll_margin) {
      // Ace scrolls the cursor flush with the bottom edge; keep the margin below it too.
      const renderer = editor.renderer
      const margin = {top: 0, bottom: model.scroll_margin}
      const scroll = renderer.scrollCursorIntoView.bind(renderer)
      renderer.setScrollMargin(0, model.scroll_margin, 0, 0)
      renderer.scrollCursorIntoView = (cursor, offset, viewMargin) => scroll(cursor, offset, viewMargin || margin)
    }
    editor.commands.addCommand({
      name: "flowdashRun",
      bindKey: {win: "Ctrl-Enter", mac: "Command-Enter"},
      exec: (ed) => {
        if (ed.completer) { ed.completer.detach() }
        model.send_msg({type: "run", text: ed.getValue()})
      },
    })
    editor.commands.addCommand({
      name: "flowdashFormat",
      bindKey: {win: "Shift-Alt-F", mac: "Shift-Alt-F"},
      exec: (ed) => {
        if (!model.can_format) return false
        model.send_msg({type: "format", text: ed.getValue()})
      },
    })
    const kept = HISTORY.get(model.target_class)
    HISTORY.delete(model.target_class)
    if (kept && kept.text === editor.getValue()) {
      editor.session.setUndoManager(kept.undo)
    }
    editor.selection.on("changeCursor", position)
    position()
    replace()
    complete()
    diagnose()
  }

  let replaced = model.replacement.seq
  function replace() {
    const {text, seq} = model.replacement
    if (seq == null || seq === replaced) return
    replaced = seq
    if (typeof text !== "string" || editor.getValue() === text) return
    const cursor = editor.getCursorPosition()
    // One undoable edit, unlike session.setValue, which resets the undo history.
    editor.session.doc.setValue(text)
    editor.clearSelection()
    editor.moveCursorToPosition(cursor)
  }

  el.textContent = ""
  attach()
  model.on("replacement", () => editor && replace())
  model.on("diagnostics", () => editor && diagnose())
  model.on("completions", () => editor && complete())
  model.on("focus", () => editor && (editor.focus(), editor.navigateFileEnd()))
  model.on("closing", () => editor && editor.completer && editor.completer.detach())
  model.on("remove", () => {
    if (!editor) return
    clear()
    HISTORY.set(model.target_class, {undo: editor.session.getUndoManager(), text: editor.getValue()})
  })
}
