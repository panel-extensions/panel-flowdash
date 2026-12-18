export function render({ model }) {
  const onMsg = (msg) => {
    if (msg && msg.type === "open_url" && typeof msg.url === "string") {
      window.open(msg.url, "_blank", "noopener,noreferrer")
    }
  }
  model.on("msg:custom", onMsg)
  model.on("remove", () => model.off("msg:custom", onMsg))
}
