export function render({el, model}) {
  let current = null
  const dispatch = (show) => {
    if (!show || model.text) {
      window.dispatchEvent(new CustomEvent("fd-answer-slot", {detail: {text: model.text, show}}))
    }
  }
  const onEnter = () => dispatch(true)
  const onLeave = () => dispatch(false)
  const events = [
    ["pointerenter", onEnter],
    ["pointerleave", onLeave],
    ["focusin", onEnter],
    ["focusout", onLeave],
  ]
  const detach = () => {
    if (current) {
      for (const [name, fn] of events) current.removeEventListener(name, fn)
      current = null
    }
  }
  const findRoot = () => {
    let root = el.getRootNode()
    while (root && root.host) {
      if (root.querySelector(".pa-answer-card-inner")) return root
      root = root.host.getRootNode()
    }
    return null
  }
  const bind = () => {
    const root = findRoot()
    const btn = model.text && root ? root.querySelector(".pa-answer-card-primary") : null
    if (btn === current) return
    detach()
    if (btn) {
      current = btn
      for (const [name, fn] of events) current.addEventListener(name, fn)
    }
  }
  let observer = null
  let observed = null
  const sync = () => {
    const root = findRoot()
    const target = root ? (root.querySelector(".pa-answer-card-footer") ?? root) : null
    if (target && target !== observed) {
      observer?.disconnect()
      observer = new MutationObserver(bind)
      observer.observe(target, {childList: true, subtree: true})
      observed = target
    }
    bind()
    if (!model.text) dispatch(false)
  }
  queueMicrotask(sync)
  model.on("after_layout", sync)
  model.on("text", sync)
  model.on("remove", () => {
    observer?.disconnect()
    observer = null
    observed = null
    detach()
    dispatch(false)
  })
}
