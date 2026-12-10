export function render() {
  const model = window.Bokeh?.Models?.get("panel.models.vega.VegaPlot")
  const view = model?.prototype.default_view?.prototype
  // A Panel with the fix defines after_resize on the view itself.
  if (view != null && view._schedule_resize != null && !Object.hasOwn(view, "after_resize")) {
    const after_resize = view.after_resize
    view.after_resize = function() {
      after_resize.call(this)
      this._schedule_resize()
    }
  }
  const span = document.createElement("span")
  span.style.display = "none"
  return span
}
