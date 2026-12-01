export function render({model}) {
  const onBeforeUnload = (event) => {
    if (model.active) {
      event.preventDefault()
      event.returnValue = ""
    }
  }
  window.addEventListener("beforeunload", onBeforeUnload)
  model.on("remove", () => window.removeEventListener("beforeunload", onBeforeUnload))
}
