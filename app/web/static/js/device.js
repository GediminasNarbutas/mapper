// What kind of device is this? Other scripts ask here instead of repeating media queries.
// The CSS decides the layout (see the two blocks at the end of app.css); the JS only needs the
// answers that CSS cannot give: should hover cards exist, and is the phone layout active.
window.mapperDevice = (function () {
  // "hover: none" = the main input cannot hover (a finger): no hover cards, bigger pins.
  const touch = window.matchMedia("(hover: none)").matches;
  // Must be the same query as the "compact" block in app.css.
  const compactQuery = window.matchMedia("(max-width: 900px), (max-height: 500px)");
  function compact() {
    return compactQuery.matches;
  }
  return { touch, compact };
})();
