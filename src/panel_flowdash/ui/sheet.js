export function render({ el, model }) {
  const apply = () => {
    let node = el
    while (node) {
      if (node.getAttribute && (node.getAttribute("role") === "dialog" ||
          node.classList.contains("MuiDrawer-paper"))) {
        if (!node.getAttribute("role")) { node.setAttribute("role", "region") }
        node.setAttribute("aria-label", model.label)
        if (node.getAttribute("role") === "dialog") { return }
      }
      node = node.parentElement || (node.getRootNode && node.getRootNode().host)
    }
  }
  const observer = new ResizeObserver(apply)
  observer.observe(el)
  model.on("label", apply)
  model.on("remove", () => observer.disconnect())
  apply()
}
