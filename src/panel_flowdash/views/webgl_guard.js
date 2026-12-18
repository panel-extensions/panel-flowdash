export function render({ model }) {
  let ok = false;
  try {
    const canvas = document.createElement("canvas");
    ok = !!(canvas.getContext("webgl2") || canvas.getContext("webgl"));
  } catch (e) {
    ok = false;
  }
  model.available = ok;
  const el = document.createElement("div");
  el.style.display = ok ? "none" : "block";
  el.style.padding = "8px 12px";
  el.style.fontSize = "var(--fd-text-md, 0.8125rem)";
  el.style.color = "var(--mui-palette-text-secondary, inherit)";
  el.textContent = "WebGL is unavailable in this browser; deck.gl maps require WebGL.";
  return el;
}
