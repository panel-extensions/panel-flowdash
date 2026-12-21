const webUrl = (url) => {
  try {
    const parsed = new URL(url)
    return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : null
  } catch {
    return null
  }
}

export function render({ model }) {
  const onMsg = (msg) => {
    const url = msg && msg.type === "open_url" && typeof msg.url === "string" ? webUrl(msg.url) : null
    if (url) {
      window.open(url, "_blank", "noopener,noreferrer")
    }
  }
  model.on("msg:custom", onMsg)
  model.on("remove", () => model.off("msg:custom", onMsg))
}
