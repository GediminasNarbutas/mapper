// Drag handle between the map and the side panel. The panel sits on the right, so dragging
// left makes it wider. Width limits: 280px .. 70% of the window. The chosen width is
// remembered per browser. Styles are set through the CSSOM (element.style), which the CSP allows.
(function () {
  const side = document.getElementById("side");
  const handle = document.getElementById("side-resizer");
  const STORAGE_KEY = "mapper.sidePanelWidth";
  const MIN = 280;
  const DEFAULT = 520;
  const STEP = 16;

  function maxWidth() {
    return Math.max(MIN, Math.floor(window.innerWidth * 0.7));
  }

  function clamp(px) {
    return Math.min(maxWidth(), Math.max(MIN, Math.round(px)));
  }

  // Leaflet caches the container size: tell it after the map got wider/narrower, once per frame.
  let framePending = false;
  function refreshMap() {
    if (framePending) return;
    framePending = true;
    requestAnimationFrame(() => {
      framePending = false;
      window.mapperMap.invalidateSize();
    });
  }

  function setWidth(px) {
    const width = clamp(px);
    side.style.width = width + "px";
    handle.setAttribute("aria-valuenow", String(width));
    handle.setAttribute("aria-valuemax", String(maxWidth()));
    refreshMap();
    return width;
  }

  function save(width) {
    try {
      localStorage.setItem(STORAGE_KEY, String(width));
    } catch (e) {
      // storage blocked (private mode): the width just is not remembered
    }
  }

  function load() {
    try {
      const value = Number(localStorage.getItem(STORAGE_KEY));
      return Number.isFinite(value) && value > 0 ? value : DEFAULT;
    } catch (e) {
      return DEFAULT;
    }
  }

  handle.setAttribute("aria-valuemin", String(MIN));
  setWidth(load());

  let startX = 0;
  let startWidth = 0;
  let dragging = false;

  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== undefined && event.button !== 0) return;
    dragging = true;
    startX = event.clientX;
    startWidth = side.getBoundingClientRect().width;
    handle.setPointerCapture(event.pointerId);
    handle.classList.add("dragging");
    document.body.classList.add("resizing");
    event.preventDefault();
  });

  handle.addEventListener("pointermove", (event) => {
    if (!dragging) return;
    setWidth(startWidth + (startX - event.clientX));
  });

  function endDrag() {
    if (!dragging) return;
    dragging = false;
    handle.classList.remove("dragging");
    document.body.classList.remove("resizing");
    save(Math.round(side.getBoundingClientRect().width));
  }
  handle.addEventListener("pointerup", endDrag);
  handle.addEventListener("pointercancel", endDrag);

  handle.addEventListener("keydown", (event) => {
    const current = side.getBoundingClientRect().width;
    let next = null;
    if (event.key === "ArrowLeft") next = current + STEP; // handle moves left: panel grows
    else if (event.key === "ArrowRight") next = current - STEP;
    else if (event.key === "Home") next = MIN;
    else if (event.key === "End") next = maxWidth();
    if (next === null) return;
    event.preventDefault();
    save(setWidth(next));
  });

  // Double-click resets to the default width.
  handle.addEventListener("dblclick", () => save(setWidth(DEFAULT)));

  // A smaller window lowers the 70% limit: keep the panel inside it.
  window.addEventListener("resize", () => {
    if (side.hidden) return;
    setWidth(side.getBoundingClientRect().width);
  });
})();
