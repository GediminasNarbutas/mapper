// Phone navigation. On a compact screen (see the "compact" block in app.css) the side panel is
// split into full-screen views, chosen with the tab bar at the bottom: Map | Listings | Filters |
// Scrape. This file only records the choice as `body[data-view]`; the CSS shows and hides the
// panels. On desktop none of this is visible and the attributes are simply ignored.
(function () {
  const body = document.body;
  const tabs = document.querySelectorAll("#tabbar button[data-view]");
  const toolsButton = document.getElementById("btn-tools");
  const tabCount = document.getElementById("tab-count");

  // Views whose content sits inside a <details>: it must be open for the content to show.
  const DETAILS_OF_VIEW = { list: "list-panel", filters: "filters" };

  function show(view) {
    body.dataset.view = view;
    // "Hide panel" (desktop) leaves the panel hidden; the phone views need it back.
    if (view !== "map") window.mapperPanel.setVisible(true);
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.view === view));
    const details = document.getElementById(DETAILS_OF_VIEW[view]);
    if (details) details.open = true;
  }

  for (const tab of tabs) tab.addEventListener("click", () => show(tab.dataset.view));

  // "Menu" folds the toolbar's area/history buttons in and out.
  toolsButton.addEventListener("click", () => {
    const open = !body.classList.contains("tools-open");
    body.classList.toggle("tools-open", open);
    toolsButton.setAttribute("aria-expanded", String(open));
  });

  // Editing the search area needs the whole map and the toolbar buttons (area.js announces it).
  document.addEventListener("mapper:editing", (event) => {
    body.classList.toggle("area-editing", event.detail.on);
    if (event.detail.on) show("map");
  });

  // Tapping a card in the list: go to the map, where its popup opens (list.js sends this).
  document.addEventListener("mapper:listing-picked", () => show("map"));

  document.addEventListener("mapper:listings", (event) => {
    tabCount.textContent = "(" + event.detail.listings.length + ")";
  });

  // Leaflet only notices window resizes. The map also changes size when the toolbar grows
  // (Menu), the tab bar hides, or the phone rotates, so watch the map box itself.
  new ResizeObserver(() => window.mapperMap.invalidateSize()).observe(
    document.getElementById("map")
  );

  show("map");
})();
