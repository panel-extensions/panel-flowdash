// Installed before Panel attaches any shadow roots. Keep both timestamps on
// Chromium's navigation clock, independent of Playwright's polling interval.
(() => {
  window.changed = 0
  window.routeSettled = () => window.Bokeh?.documents?.[0]?.is_idle && window.firstSeen
    && document.fonts.status === 'loaded' && performance.now() - window.changed > 250
  const roots = [document]
  const changes = new MutationObserver(() => { window.changed = performance.now() })
  const options = {childList: true, characterData: true, subtree: true}
  changes.observe(document, options)
  const attach = Element.prototype.attachShadow
  Element.prototype.attachShadow = function (args) {
    const root = attach.call(this, args)
    roots.push(root)
    changes.observe(root, options)
    return root
  }
  function firstContent() {
    for (const root of roots) {
      if (!root.isConnected) continue
      const item = root.querySelector(FIRST_SELECTOR)
      if (item?.checkVisibility({opacityProperty: true, visibilityProperty: true}) && item.getBoundingClientRect().height > 0) {
        window.firstSeen = performance.now()
        return
      }
    }
    requestAnimationFrame(firstContent)
  }
  requestAnimationFrame(firstContent)
})()
