// Show/hide the side panel. The map is the main thing: hiding the panel gives it the full width.
// `window.mapperPanel.setVisible` is shared with tabs.js: a panel hidden on desktop must come back
// when the phone layout needs it (the `hidden` attribute beats the compact CSS).
window.mapperPanel = (function () {
  const side = document.getElementById("side");
  const handle = document.getElementById("side-resizer");
  const button = document.getElementById("btn-panel");

  // The panel keeps its width while hidden (resize.js sets it), so showing it restores it.
  function setVisible(on) {
    side.hidden = !on;
    handle.hidden = !on; // no resize handle without a panel
    button.textContent = on ? "Hide panel" : "Show panel";
    button.setAttribute("aria-expanded", String(on));
    // Leaflet caches the container size, so tell it the map got wider/narrower.
    window.mapperMap.invalidateSize();
  }

  button.addEventListener("click", () => setVisible(side.hidden));

  return { setVisible };
})();
