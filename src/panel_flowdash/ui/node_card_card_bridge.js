import {deepFindAll} from "./_dom.js"

// Looked up in Bokeh's view tree, which is far cheaper than walking every shadow root
// on the page, and finds nothing until the canvas is rendered.
// Only a connected view counts: a canvas torn down as it moves between Dataflow and
// Split may still be in the tree while its replacement is built.
function findCanvasRoot(view, canvasClass) {
  if (!canvasClass) return document;
  const canvas = view.owner.query_one((v) =>
    Boolean(v.el?.isConnected && v.model.css_classes?.includes(canvasClass)),
  );
  return canvas?.shadow_el ?? null;
}

// React Flow renders its nodes in the canvas's own shadow root, so only the document
// fallback has to look inside every shadow root on the page.
function query(root, selector) {
  return root === document ? deepFindAll(root, selector) : [...root.querySelectorAll(selector)];
}

function syncAll(root, allHandles) {
  if (!root || !allHandles) return;
  for (const flowNode of query(root, ".react-flow__node")) {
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
}

const VIEW_ONLY = new Set(["toggle_collapse"]);

// What the page knows of each card's handles: those the model last carried, with the
// changes sent as messages since applied. Kept per model, so a view rendered again has them.
const KNOWN = new WeakMap();

export function render({ el, model, view }) {
  el.style.display = "none";
  const known = () => {
    if (!KNOWN.has(view.model)) KNOWN.set(view.model, { ...model.handles });
    return KNOWN.get(view.model);
  };
  let rafId = null;
  let observer = null;
  let observed = null;
  let waitUntil = 0;

  // The editor bumps canvas_mounts when it shows the canvas. Its view may still be
  // building then, so look for it on the next frames for a while. Once found, its
  // shadow root is observed until React Flow renders the node container, and then
  // only that container, so cards that render later are styled too.
  const scheduleSync = () => {
    if (rafId !== null) return;
    rafId = requestAnimationFrame(() => {
      rafId = null;
      const root = findCanvasRoot(view, model.canvas_class);
      observe(root && (query(root, ".react-flow__nodes")[0] ?? root));
      if (root) {
        syncAll(root, known());
      } else if (performance.now() < waitUntil) {
        scheduleSync();
      }
    });
  };

  const observe = (target) => {
    if (target === observed) return;
    if (observer) observer.disconnect();
    observer = null;
    observed = target;
    if (!target) return;
    observer = new MutationObserver(scheduleSync);
    observer.observe(target, { childList: true, subtree: true });
  };

  const onMount = () => {
    waitUntil = performance.now() + 5000;
    scheduleSync();
  };

  if (model.canvas_mounts || !model.canvas_class) onMount();
  model.on("canvas_mounts", onMount);
  model.on("handles", () => {
    KNOWN.set(view.model, { ...model.handles });
    scheduleSync();
  });
  const onMsg = (msg) => {
    if (!msg?.handles) return;
    if (msg.reset) {
      KNOWN.set(view.model, { ...msg.handles });
    } else {
      const handles = known();
      for (const id of msg.removed ?? []) delete handles[id];
      Object.assign(handles, msg.handles);
    }
    scheduleSync();
  };
  model.on("msg:custom", onMsg);
  // Until this arrives the server sends every change as the handles property;
  // it answers with all of them and then sends only what changes.
  model.send_msg({ ready: true });

  const locate = (ev) => {
    const path = ev.composedPath();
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
    presses.forEach((type) => window.removeEventListener(type, onPress, true));
    window.removeEventListener("click", onClick, true);
    model.off("msg:custom", onMsg);
    if (observer) observer.disconnect();
    if (rafId !== null) cancelAnimationFrame(rafId);
  });
}
