// Show/hide the side panel. The map is the main thing: hiding the panel gives it the full width.
(function () {
  const side = document.getElementById("side");
  const handle = document.getElementById("side-resizer");
  const button = document.getElementById("btn-panel");

  // The panel keeps its width while hidden (resize.js sets it), so showing it restores it.
  button.addEventListener("click", () => {
    side.hidden = !side.hidden;
    handle.hidden = side.hidden; // no resize handle without a panel
    button.textContent = side.hidden ? "Show panel" : "Hide panel";
    button.setAttribute("aria-expanded", String(!side.hidden));
    // Leaflet caches the container size, so tell it the map got wider/narrower.
    window.mapperMap.invalidateSize();
  });
})();
