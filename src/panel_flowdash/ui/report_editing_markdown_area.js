export function render({ model, el }) {
  const preview = document.createElement("div")
  preview.className = "fd-md-preview"
  preview.tabIndex = 0
  preview.setAttribute("role", "button")
  preview.setAttribute("aria-label", "Edit this text")
  const area = document.createElement("textarea")
  area.className = "fd-md-area"
  area.rows = 3
  area.setAttribute("aria-label", "Text, in Markdown")
  area.placeholder = model.placeholder
  area.value = model.value
  el.append(preview, area)

  const grow = () => {
    area.style.height = "auto"
    area.style.height = `${area.scrollHeight + 2}px`
  }
  const focused = () => area.getRootNode().activeElement === area
  const commit = () => { if (area.value !== model.value) { model.value = area.value } }
  const show = () => {
    if (model.html) {
      preview.innerHTML = model.html
    } else {
      preview.innerHTML = ""
      const empty = document.createElement("p")
      empty.className = "fd-md-empty"
      empty.textContent = model.placeholder
      preview.append(empty)
    }
    if (model.disabled && model.active) {
      model.active = false
    }
    preview.setAttribute("aria-disabled", model.disabled ? "true" : "false")
    preview.tabIndex = model.disabled ? -1 : 0
    area.disabled = !!model.disabled
    preview.hidden = model.active
    area.hidden = !model.active
    if (model.active) {
      requestAnimationFrame(() => {
        grow()
        if (!focused()) { area.focus() }
      })
    }
  }
  const open = (event) => {
    if (model.disabled) { return }
    if (event.target.closest && event.target.closest("a")) { return }
    model.active = true
  }
  preview.addEventListener("click", open)
  preview.addEventListener("keydown", (event) => {
    if (model.disabled) { return }
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); model.active = true }
  })
  area.addEventListener("input", grow)
  area.addEventListener("blur", commit)
  area.addEventListener("keydown", (event) => {
    if (event.key === "Escape" || (event.key === "Enter" && (event.ctrlKey || event.metaKey))) {
      event.preventDefault()
      event.stopPropagation()
      commit()
      model.active = false
    }
  })

  const select = (start, end) => { area.setSelectionRange(start, end); area.focus() }
  const wrap = (before, after, fallback) => {
    const start = area.selectionStart
    const end = area.selectionEnd
    const text = area.value.slice(start, end) || fallback
    area.setRangeText(before + text + after, start, end, "end")
    select(start + before.length, start + before.length + text.length)
  }
  const list = () => {
    const value = area.value
    const start = value.lastIndexOf("\n", area.selectionStart - 1) + 1
    let end = value.indexOf("\n", Math.max(area.selectionEnd - 1, start))
    if (end < 0) { end = value.length }
    const lines = value.slice(start, end).split("\n")
    const listed = lines.every((line) => line.startsWith("- "))
    const text = lines.map((line) => listed ? line.slice(2) : `- ${line}`).join("\n")
    area.setRangeText(text, start, end, "end")
    select(start + text.length, start + text.length)
  }
  model.on("msg:custom", (msg) => {
    if (!model.active) { return }
    if (msg.action === "bold") { wrap("**", "**", "bold text") }
    else if (msg.action === "italic") { wrap("*", "*", "italic text") }
    else if (msg.action === "link") {
      const start = area.selectionStart
      const text = area.value.slice(start, area.selectionEnd) || "link text"
      area.setRangeText(`[${text}](https://)`, start, area.selectionEnd, "end")
      select(start + text.length + 3, start + text.length + 11)
    }
    else if (msg.action === "list") { list() }
    else if (msg.action === "insert" && typeof msg.text === "string") {
      area.setRangeText(msg.text, area.selectionStart, area.selectionEnd, "end")
      area.focus()
    }
    grow()
    commit()
  })
  model.on("value", () => {
    if (area.value !== model.value && !focused()) { area.value = model.value; grow() }
  })
  model.on("html", show)
  model.on("active", show)
  model.on("disabled", show)
  show()
}
