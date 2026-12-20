let available;

function probe() {
  try {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2") || canvas.getContext("webgl");
    gl?.getExtension("WEBGL_lose_context")?.loseContext();
    return gl != null;
  } catch {
    return false;
  }
}

export function render({ model }) {
  available ??= probe();
  model.available = available;
  const el = document.createElement("div");
  el.style.display = available ? "none" : "block";
  el.style.padding = "8px 12px";
  el.style.fontSize = "var(--fd-text-md, 0.8125rem)";
  el.style.color = "var(--mui-palette-text-secondary, inherit)";
  el.textContent = "WebGL is unavailable in this browser; deck.gl maps require WebGL.";
  return el;
}
