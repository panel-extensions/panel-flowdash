function render({ model, el }) {
  const group = document.createElement("div")
  group.className = "group"
  group.setAttribute("role", "radiogroup")
  el.appendChild(group)

  function options() { return Array.from(group.querySelectorAll("[role=radio]")) }

  function choose(i, focus) {
    const all = options()
    if (!all.length) { return }
    i = Math.max(0, Math.min(all.length - 1, i))
    if (model.index !== i) { model.index = i }
    sync()
    if (focus) { all[i].focus() }
  }

  function sync() {
    group.setAttribute("aria-label", model.label || "")
    options().forEach((option, i) => {
      const checked = i === model.index
      option.setAttribute("aria-checked", checked ? "true" : "false")
      option.tabIndex = checked ? 0 : -1
      option.classList.toggle("checked", checked)
    })
  }

  function build() {
    group.replaceChildren()
    ;(model.items || []).forEach((item, i) => {
      const option = document.createElement("div")
      option.setAttribute("role", "radio")
      option.className = "option"
      const icon = document.createElement("span")
      icon.className = "mi"
      icon.setAttribute("aria-hidden", "true")
      icon.textContent = item.icon || "dashboard"
      const text = document.createElement("span")
      text.className = "text"
      const title = document.createElement("span")
      title.className = "title"
      title.textContent = item.label || ""
      const description = document.createElement("span")
      description.className = "description"
      description.textContent = item.description || ""
      text.append(title, description)
      option.append(icon, text)
      option.addEventListener("click", () => choose(i, true))
      option.addEventListener("keydown", (event) => {
        const last = options().length - 1
        const moves = {ArrowDown: i + 1, ArrowRight: i + 1, ArrowUp: i - 1, ArrowLeft: i - 1, Home: 0, End: last}
        if (event.key in moves) {
          event.preventDefault()
          let next = moves[event.key]
          if (next > last) { next = 0 }
          if (next < 0) { next = last }
          choose(next, true)
        } else if (event.key === "Enter" || event.key === " ") {
          event.preventDefault()
          choose(i, true)
        }
      })
      group.appendChild(option)
    })
    sync()
  }

  build()
  model.on("items", build)
  model.on(["index", "label"], sync)
}
export default { render }
