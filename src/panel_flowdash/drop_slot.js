export function render({el, model}) {
  const show = (event) => {
    el.replaceChildren()
    const {text, show} = event.detail || {}
    if (!show || !text) { return }
    const slot = document.createElement("div")
    slot.className = "explore-drop-slot"
    const what = document.createElement("div")
    what.className = "what"
    what.textContent = `+ ${text} goes here`
    const why = document.createElement("div")
    why.className = "why"
    why.textContent = "Add to this dashboard puts it below the tiles."
    slot.append(what, why)
    el.append(slot)
  }
  window.addEventListener("fd-answer-slot", show)
  model.on("remove", () => window.removeEventListener("fd-answer-slot", show))
}
