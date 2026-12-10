export function render({ model }) {
  const apply = () => {
    if (model.title) {
      document.title = model.title
    }
  }
  apply()
  model.on("title", apply)
  return document.createElement("span")
}
