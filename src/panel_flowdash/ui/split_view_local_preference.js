export function render({ model }) {
  function read() {
    try {
      const value = window.localStorage.getItem(model.key)
      if (value != null || !model.legacy_key) { return value }
      const legacy = window.localStorage.getItem(model.legacy_key)
      if (legacy != null) { window.localStorage.setItem(model.key, legacy) }
      return legacy
    } catch (e) { return null }
  }
  function write() {
    if (model.value == null) { return }
    try { window.localStorage.setItem(model.key, model.value) } catch (e) {}
  }
  function measure() {
    if (model.window_width !== window.innerWidth) { model.window_width = window.innerWidth }
  }
  let timer = null
  function onResize() {
    clearTimeout(timer)
    timer = setTimeout(measure, 150)
  }
  measure()
  model.send_msg({type: "load", value: read()})
  model.on("value", write)
  window.addEventListener("resize", onResize)
  model.on("remove", () => {
    clearTimeout(timer)
    window.removeEventListener("resize", onResize)
  })
}
