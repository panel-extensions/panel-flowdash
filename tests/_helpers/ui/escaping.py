# Collects what the payloads produced, in the page and in every shadow root.
_FOUND = """() => {
  const roots = [document];
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot);
    }
  }
  const found = {math: 0, images: [], links: [], text: ""};
  for (const root of roots) {
    found.math += root.querySelectorAll("mjx-container").length;
    for (const img of root.querySelectorAll("img")) {
      if ((img.getAttribute("src") || "").includes("evil")) found.images.push(img.getAttribute("src"));
    }
    for (const a of root.querySelectorAll("a[href]")) {
      const href = a.getAttribute("href");
      if (/evil|javascript|data:|vbscript/i.test(href)) found.links.push(href);
    }
    for (const a of root.querySelectorAll("mjx-container a")) {
      a.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true}));
    }
  }
  return found;
}"""
