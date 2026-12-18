function findAll(root, selector, acc = []) {
  if (!root) return acc;
  if (root.shadowRoot) findAll(root.shadowRoot, selector, acc);
  if (!root.querySelectorAll) return acc;
  root.querySelectorAll(selector).forEach((el) => acc.push(el));
  root.querySelectorAll("*").forEach((el) => {
    if (el.shadowRoot) findAll(el.shadowRoot, selector, acc);
  });
  return acc;
}

function findCanvasRoot(canvasClass) {
  if (!canvasClass) return document;
  const hosts = findAll(document, `.${CSS.escape(canvasClass)}`);
  return hosts[0] || null;
}

function syncAll(canvasClass, allHandles) {
  const root = findCanvasRoot(canvasClass);
  if (!root || !allHandles) return false;
  const nodes = findAll(root, ".react-flow__node");
  if (!nodes.length) return false;
  for (const flowNode of nodes) {
    const nid = flowNode.dataset.id;
    const handles = allHandles[nid];
    if (!handles) continue;
    const inHandles = flowNode.querySelectorAll(".react-flow__handle-left");
    const outHandles = flowNode.querySelectorAll(".react-flow__handle-right");
    const applyList = (els, prefix) => {
      els.forEach((h) => {
        const id = h.dataset.handleid;
        const meta = handles[`${prefix}:${id}`];
        if (!meta) return;
        if (meta.color) h.style.setProperty("--fd-hc", meta.color);
        if (meta.dark_color) h.style.setProperty("--fd-hc-dark", meta.dark_color);
        h.classList.toggle("fd-handle-missing", !!meta.missing);
        h.classList.toggle("fd-handle-optional", !!meta.optional);
        h.classList.toggle("fd-handle-hidden", !!meta.hidden);
        if (meta.tooltip) {
          h.dataset.tooltip = meta.tooltip;
          h.setAttribute("aria-label", meta.tooltip);
        }
      });
    };
    applyList(inHandles, "in");
    applyList(outHandles, "out");
  }
  return true;
}

const VIEW_ONLY = new Set(["toggle_collapse"]);

export function render({ el, model }) {
  el.style.display = "none";
  let rafId = null;
  let pollTimer = null;
  let observer = null;
  let observedNodesEl = null;

  const scheduleSync = () => {
    if (rafId !== null) return;
    rafId = requestAnimationFrame(() => {
      rafId = null;
      syncAll(model.canvas_class, model.handles);
      attachObserver();
    });
  };

  const attachObserver = () => {
    const root = findCanvasRoot(model.canvas_class);
    if (!root) return;
    const nodesEl = findAll(root, ".react-flow__nodes")[0];
    if (!nodesEl || nodesEl === observedNodesEl) return;
    if (observer) observer.disconnect();
    observedNodesEl = nodesEl;
    observer = new MutationObserver(() => scheduleSync());
    observer.observe(nodesEl, { childList: true, subtree: true });
  };

  const pollInitial = (tries = 0) => {
    const ok = syncAll(model.canvas_class, model.handles);
    attachObserver();
    if (!ok && tries < 30) {
      pollTimer = setTimeout(() => pollInitial(tries + 1), 150);
    }
  };

  pollInitial();
  model.on("handles", scheduleSync);

  const locate = (ev) => {
    const path = ev.composedPath ? ev.composedPath() : [ev.target];
    let actionEl = null;
    let flowNode = null;
    let inCanvas = !model.canvas_class;
    for (const item of path) {
      if (!item || !item.classList) continue;
      if (!actionEl && item.dataset && item.dataset.fdAction) {
        actionEl = item;
      }
      if (!flowNode && item.classList.contains("react-flow__node")) {
        flowNode = item;
      }
      if (model.canvas_class && item.classList.contains(model.canvas_class)) {
        inCanvas = true;
      }
    }
    return actionEl && flowNode && inCanvas ? { actionEl, flowNode } : null;
  };

  // Collapsing is view state, so React Flow must not see the press and select or drag the card.
  const isViewOnly = (hit) => hit && VIEW_ONLY.has(hit.actionEl.dataset.fdAction);

  const onPress = (ev) => {
    if (isViewOnly(locate(ev))) ev.stopPropagation();
  };

  const onClick = (ev) => {
    const hit = locate(ev);
    if (!hit) return;
    if (isViewOnly(hit)) ev.stopPropagation();
    model.send_msg({
      node_id: hit.flowNode.dataset.id || "",
      action: hit.actionEl.dataset.fdAction || "",
      port: hit.actionEl.dataset.fdPort || "",
    });
  };

  const presses = ["pointerdown", "mousedown", "dblclick"];
  presses.forEach((type) => window.addEventListener(type, onPress, true));
  window.addEventListener("click", onClick, true);
  model.on("remove", () => {
    clearTimeout(pollTimer);
    presses.forEach((type) => window.removeEventListener(type, onPress, true));
    window.removeEventListener("click", onClick, true);
    if (observer) observer.disconnect();
    if (rafId !== null) cancelAnimationFrame(rafId);
  });
}
