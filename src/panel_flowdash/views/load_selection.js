// Bokeh runs CustomJS modules from blob URLs, not from the page's origin.
export default async function loadSelection({url, ...args}) {
  const {default: highlight} = await import(new URL(url, document.baseURI))
  highlight(args)
}
