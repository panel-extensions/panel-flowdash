export function render({ model }) {
  const match = window.location.hash.match(/(?:^#|&)token=([^&]+)/)
  if (match) {
    const url = window.location.pathname + window.location.search
    window.history.replaceState(window.history.state, "", url)
    model.token = decodeURIComponent(match[1])
  }
  return document.createElement("span")
}
