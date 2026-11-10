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

  // Bell button: ignore / watch price-drop alerts for the whole property. Its look and labels
  // are set by paintToggle so a successful click can update it without rebuilding the table.
  function paintToggle(button, ignored) {
    button.textContent = ignored ? "\u{1F515}" : "\u{1F514}";
    button.classList.toggle("is-muted", ignored);
    const label = ignored ? "Watch price alerts (currently ignored)" : "Ignore price alerts";
    button.setAttribute("aria-label", label);
    button.title = label;
  }

  function alertCell(listing) {
    const td = cell("", "col-alerts");
    const button = fmt.el("button", "mute-btn");
    button.type = "button";
    button.dataset.alertId = String(listing.id);
    paintToggle(button, !!listing.price_alerts_ignored);
    td.appendChild(button);
    return td;
  }

  function render() {
    body.replaceChildren();
    for (const listing of sorted()) {
      const row = document.createElement("tr");
      row.dataset.id = String(listing.id);
      if (window.mapperVisit.isNew(listing)) row.classList.add("row-new");
      if (listing.price_dropped) row.classList.add("row-drop");
      if (listing.removed_at) row.classList.add("row-removed");
      if (listing.price_alerts_ignored) row.classList.add("row-muted");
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
        cell(sites ? listing.group_size + " sites" : listing.source),
        alertCell(listing)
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
  body.addEventListener("click", async (event) => {
    const toggle = event.target.closest("button.mute-btn");
    if (toggle) {
      event.stopPropagation(); // the row's own click (open popup) is not wanted here
      const id = Number(toggle.dataset.alertId);
      const listing = listings.find((l) => l.id === id);
      if (!listing) return;
      toggle.disabled = true;
      try {
        await window.mapperAlerts.set(id, !listing.price_alerts_ignored);
      } catch (e) {
        toggle.title = "Could not change alert setting: " + e.message;
        document.getElementById("filter-message").textContent =
          "Could not change alert setting: " + e.message;
      } finally {
        toggle.disabled = false;
        toggle.focus(); // keep keyboard users where they were
      }
      return;
    }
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
  // Immediate feedback after a toggle, in place (the refetch that follows rebuilds the table).
  document.addEventListener("mapper:alerts-changed", (event) => {
    const listing = listings.find((l) => l.id === event.detail.id);
    if (!listing) return;
    listing.price_alerts_ignored = event.detail.ignored;
    const row = rowOf(listing.id);
    if (!row) return;
    row.classList.toggle("row-muted", event.detail.ignored);
    paintToggle(row.querySelector("button.mute-btn"), event.detail.ignored);
  });
  document.addEventListener("mapper:marker-click", (event) => select(event.detail.id, true));
  document.addEventListener("mapper:marker-hover", (event) => {
    for (const row of body.querySelectorAll("tr.hover")) row.classList.remove("hover");
    const row = event.detail.id === null ? null : rowOf(event.detail.id);
    if (row) row.classList.add("hover");
  });
})();
