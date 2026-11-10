// Sortable table of the listings currently on the map, kept in sync with the markers:
// hovering a row highlights its marker, clicking opens the marker's popup, and clicking a
// marker highlights its row.
(function () {
  const fmt = window.mapperFormat;
  const body = document.getElementById("list-body");
  const count = document.getElementById("list-count");
  const headers = document.querySelectorAll("#list-table th[data-sort]");

  // How each column sorts. null values (no price, no area) always go last.
  const SORT_VALUE = {
    price: (l) => l.price,
    per_m2: (l) => fmt.pricePerM2(l),
    size: (l) => (l.area_m2 !== null ? l.area_m2 : l.plot_ares),
    first_seen: (l) => (l.first_seen ? new Date(l.first_seen).getTime() : null),
    type: (l) => l.type,
    source: (l) => l.source,
  };

  let listings = [];
  let sortKey = "first_seen";
  let sortDir = -1; // -1 = descending: newest first
  let selectedId = null;

  function sorted() {
    const value = SORT_VALUE[sortKey];
    return listings.slice().sort((a, b) => {
      const x = value(a);
      const y = value(b);
      if (x === null && y === null) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      if (x < y) return -sortDir;
      if (x > y) return sortDir;
      return 0;
    });
  }

  function cell(text, className) {
    return fmt.el("td", className, text);
  }

  function render() {
    body.replaceChildren();
    for (const listing of sorted()) {
      const row = document.createElement("tr");
      row.dataset.id = String(listing.id);
      if (window.mapperVisit.isNew(listing)) row.classList.add("row-new");
      if (listing.price_dropped) row.classList.add("row-drop");
      if (listing.removed_at) row.classList.add("row-removed");
      if (listing.id === selectedId) row.classList.add("selected");
      // The address as a hover hint; attributes are not parsed as HTML.
      const sites = listing.group_size > 1;
      row.title = [listing.title, listing.address, sites ? listing.group_sources.join(", ") : ""]
        .filter(Boolean)
        .join(" - ");
      const perM2 = fmt.pricePerM2(listing);
      row.append(
        cell(fmt.price(listing.price) + (listing.price_dropped ? " ↓" : ""), "num"),
        cell(perM2 === null ? "" : Math.round(perM2).toLocaleString(), "num"),
        cell(fmt.size(listing), "num"),
        cell(fmt.date(listing.first_seen)),
        cell(listing.type || ""),
        cell(sites ? listing.group_size + " sites" : listing.source)
      );
      body.appendChild(row);
    }
    count.textContent = "(" + listings.length + ")";
    for (const th of headers) {
      th.setAttribute(
        "aria-sort",
        th.dataset.sort === sortKey ? (sortDir === 1 ? "ascending" : "descending") : "none"
      );
    }
  }

  function rowOf(id) {
    return body.querySelector('tr[data-id="' + String(id) + '"]');
  }

  function select(id, scroll) {
    selectedId = id;
    for (const row of body.querySelectorAll("tr.selected")) row.classList.remove("selected");
    const row = id === null ? null : rowOf(id);
    if (row) {
      row.classList.add("selected");
      if (scroll) row.scrollIntoView({ block: "nearest" });
    }
  }

  for (const th of headers) {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      // Same column again flips the direction; a new column starts ascending
      // (except first seen, where newest first is the useful start).
      if (key === sortKey) sortDir = -sortDir;
      else {
        sortKey = key;
        sortDir = key === "first_seen" ? -1 : 1;
      }
      render();
    });
  }

  // One listener for all rows (rows are rebuilt on every refresh).
  function idOf(event) {
    const row = event.target.closest("tr[data-id]");
    return row ? Number(row.dataset.id) : null;
  }
  body.addEventListener("click", (event) => {
    const id = idOf(event);
    if (id === null) return;
    select(id, false);
    window.mapperMarkers.select(id);
  });
  let hovered = null;
  body.addEventListener("mouseover", (event) => {
    const id = idOf(event);
    if (id === hovered) return;
    if (hovered !== null) window.mapperMarkers.highlight(hovered, false);
    hovered = id;
    if (id !== null) window.mapperMarkers.highlight(id, true);
  });
  body.addEventListener("mouseleave", () => {
    if (hovered !== null) window.mapperMarkers.highlight(hovered, false);
    hovered = null;
  });

  document.addEventListener("mapper:listings", (event) => {
    listings = event.detail.listings;
    if (selectedId !== null && !listings.some((l) => l.id === selectedId)) selectedId = null;
    render();
  });
  document.addEventListener("mapper:marker-click", (event) => select(event.detail.id, true));
  document.addEventListener("mapper:marker-hover", (event) => {
    for (const row of body.querySelectorAll("tr.hover")) row.classList.remove("hover");
    const row = event.detail.id === null ? null : rowOf(event.detail.id);
    if (row) row.classList.add("hover");
  });
})();
