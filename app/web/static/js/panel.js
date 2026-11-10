// Show/hide the side panel. The map is the main thing: hiding the panel gives it the full width.
(function () {
  const side = document.getElementById("side");
  const button = document.getElementById("btn-panel");

  button.addEventListener("click", () => {
    side.hidden = !side.hidden;
    button.textContent = side.hidden ? "Show panel" : "Hide panel";
    button.setAttribute("aria-expanded", String(!side.hidden));
    // Leaflet caches the container size, so tell it the map got wider/narrower.
    window.mapperMap.invalidateSize();
  });
})();
