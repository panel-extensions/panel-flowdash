function isEditable(el) {
  if (!el) return false;
  const tag = (el.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (el.isContentEditable) return true;
  if (el.closest && el.closest(".ace_editor")) return true;
  return false;
}

export function render({ el, model }) {
  el.style.display = "none";
  const onKeyDown = (ev) => {
    if (!model.active || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const path = ev.composedPath ? ev.composedPath() : [ev.target];
    if (path.some(isEditable)) return;
    const key = (ev.key || "").toLowerCase();
    if (key === "p" || key === "c") {
      ev.preventDefault();
      model.send_msg({ key });
    }
  };
  window.addEventListener("keydown", onKeyDown);
  model.on("remove", () => window.removeEventListener("keydown", onKeyDown));
}
