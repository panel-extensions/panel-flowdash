export function render({ el, model }) {
  const observer = new IntersectionObserver((entries) => {
    const shown = entries.some((entry) => entry.isIntersecting)
    if (model.shown !== shown) {
      model.shown = shown
    }
  })
  observer.observe(el)
  model.on("remove", () => observer.disconnect())
}
