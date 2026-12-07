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
  // Rows ticked for "Mark as duplicates". Kept across re-renders (sorting); ids that are no
  // longer listed (filtered out) are dropped when the listings change.
  const picked = new Set();
  const dupButton = document.getElementById("btn-duplicates");
  const dupMessage = document.getElementById("dup-message");
  const sortSelect = document.getElementById("list-sort");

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

  // Title and address in one cell: hidden on desktop (the popup shows them), but it is the main
  // line of a card on a phone. textContent only: both come from scraped pages.
  function whereCell(listing) {
    const td = cell("", "col-where");
    td.append(
      fmt.el("div", "where-title", listing.title || ""),
      fmt.el("div", "where-address", listing.address || "")
    );
    if (listing.gone_reason) {
      td.appendChild(fmt.el("div", "where-gone", "Link check: " + listing.gone_reason));
    }
    return td;
  }

  function pickCell(listing) {
    const td = cell("", "col-pick");
    const box = fmt.el("input", "pick-box");
    box.type = "checkbox";
    box.checked = picked.has(listing.id);
    box.dataset.pickId = String(listing.id);
    box.setAttribute("aria-label", "Select listing");
    td.appendChild(box);
    return td;
  }

  // One selection (the ticks) feeds three actions: mark as duplicates (2 or more), and turn price
  // alerts off or on (1 or more). "Select all shown" ticks every row of the current filter.
  const pickAll = document.getElementById("pick-all");
  const alertsOff = document.getElementById("btn-alerts-off");
  const alertsOn = document.getElementById("btn-alerts-on");
  const bulkMessage = document.getElementById("bulk-message");
  // Merging is hard to notice when "Select all" was ticked for the alert buttons: a merge of a
  // selection made that way, or of more than CONFIRM_MERGE_ABOVE rows, is confirmed first. The
  // server merges at most MAX_MERGE ads at a time.
  const CONFIRM_MERGE_ABOVE = 5;
  const MAX_MERGE = 50;
  let selectedAll = false; // the selection came from "Select all shown" (cleared by a manual tick)
  let alertsBusy = false; // a bulk alert request is running

  function paintDupButton() {
    dupButton.textContent = "Mark as duplicates (" + picked.size + ")";
    dupButton.disabled = picked.size < 2 || picked.size > MAX_MERGE;
    dupButton.title =
      picked.size > MAX_MERGE
        ? "At most " + MAX_MERGE + " listings can be marked as duplicates at once"
        : "Tick two or more listings that are the same property";
    alertsOff.textContent = "Turn alerts off (" + picked.size + ")";
    alertsOn.textContent = "Turn alerts on (" + picked.size + ")";
    alertsOff.disabled = alertsOn.disabled = alertsBusy || picked.size < 1;
    pickAll.checked = listings.length > 0 && picked.size === listings.length;
    pickAll.indeterminate = picked.size > 0 && picked.size < listings.length;
    pickAll.disabled = listings.length === 0;
  }

  function bulkSay(text, isError) {
    bulkMessage.textContent = text;
    bulkMessage.className = isError ? "error" : "";
  }

  // "2 sites" for ads on different sites; "2 ads" when sites repeat (a manual same-site merge).
  function groupLabel(listing) {
    const distinct = new Set(listing.group_sources).size;
    return distinct === listing.group_size
      ? listing.group_size + " sites"
      : listing.group_size + " ads";
  }

  // Less important columns, dropped one by one while the table is wider than its panel. The
  // CSS container queries guess from the panel width, but column widths depend on the font
  // (a Linux fallback font is wider than Segoe UI), so the real width decides here. Without
  // this the bell column could sit under the panel's scrollbar.
  const DROPPABLE = ["hide-source", "hide-date", "hide-type"];
  const table = document.getElementById("list-table");
  const wrap = document.getElementById("list-wrap");
  function fitColumns() {
    table.classList.remove(...DROPPABLE);
    for (const name of DROPPABLE) {
      if (table.scrollWidth <= wrap.clientWidth) break;
      table.classList.add(name);
    }
  }
  // The panel can be dragged wider or narrower.
  if (window.ResizeObserver) new ResizeObserver(fitColumns).observe(wrap);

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
        cell(fmt.price(listing.price) + (listing.price_dropped ? " ↓" : ""), "num col-price"),
        cell(perM2 === null ? "" : Math.round(perM2).toLocaleString(), "num col-perm2"),
        cell(fmt.size(listing), "num col-size"),
        cell(fmt.date(listing.first_seen), "col-date"),
        cell(listing.type || "", "col-type"),
        cell(sites ? groupLabel(listing) : listing.source, "col-source"),
        alertCell(listing),
        pickCell(listing),
        whereCell(listing)
      );
      body.appendChild(row);
    }
    count.textContent = "(" + listings.length + ")";
    paintDupButton();
    for (const th of headers) {
      th.setAttribute(
        "aria-sort",
        th.dataset.sort === sortKey ? (sortDir === 1 ? "ascending" : "descending") : "none"
      );
    }
    // The phone's sort menu mirrors the table headers; a sort it has no entry for shows blank.
    sortSelect.value = sortKey + ":" + sortDir;
    fitColumns();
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

  // The phone has no clickable table headers: the sort menu sets the same two variables.
  sortSelect.addEventListener("change", () => {
    const [key, dir] = sortSelect.value.split(":");
    sortKey = key;
    sortDir = Number(dir);
    render();
  });

  // One listener for all rows (rows are rebuilt on every refresh).
  function idOf(event) {
    const row = event.target.closest("tr[data-id]");
    return row ? Number(row.dataset.id) : null;
  }
  body.addEventListener("click", async (event) => {
    let box = event.target.closest("input.pick-box");
    // The tick cell is bigger than the box (a finger needs 44px): a tap beside the box ticks it.
    const tickCell = event.target.closest("td.col-pick");
    if (!box && tickCell) {
      box = tickCell.querySelector("input.pick-box");
      box.checked = !box.checked;
    }
    if (box) {
      event.stopPropagation(); // ticking must not open the popup
      const id = Number(box.dataset.pickId);
      if (box.checked) picked.add(id);
      else picked.delete(id);
      selectedAll = false;
      dupMessage.textContent = "";
      bulkSay("");
      paintDupButton();
      return;
    }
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
        // Two places: on a phone only one of the list and filter views is on screen.
        const text = "Could not change alert setting: " + e.message;
        document.getElementById("filter-message").textContent = text;
        dupMessage.textContent = text;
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
    // The phone layout shows the list full screen: this takes it to the map (see tabs.js).
    document.dispatchEvent(new CustomEvent("mapper:listing-picked", { detail: { id } }));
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

  pickAll.addEventListener("change", () => {
    picked.clear();
    selectedAll = pickAll.checked;
    if (pickAll.checked) for (const l of listings) picked.add(l.id);
    for (const box of body.querySelectorAll("input.pick-box")) {
      box.checked = picked.has(Number(box.dataset.pickId));
    }
    dupMessage.textContent = "";
    bulkSay("");
    paintDupButton();
  });

  async function bulkAlerts(ignored) {
    const ids = [...picked];
    alertsBusy = true;
    paintDupButton();
    bulkSay("");
    try {
      const updated = await window.mapperAlerts.setMany(ids, ignored);
      bulkSay(
        "Alerts turned " + (ignored ? "off" : "on") + " for " + updated +
          (updated === 1 ? " listing." : " listings.")
      );
    } catch (e) {
      bulkSay("Could not change alerts: " + e.message, true);
    } finally {
      alertsBusy = false;
      paintDupButton();
    }
  }
  alertsOff.addEventListener("click", () => bulkAlerts(true));
  alertsOn.addEventListener("click", () => bulkAlerts(false));

  dupButton.addEventListener("click", async () => {
    if (
      (selectedAll || picked.size > CONFIRM_MERGE_ABOVE) &&
      !window.confirm("Mark these " + picked.size + " listings as the SAME property?")
    ) {
      return;
    }
    dupButton.disabled = true;
    dupMessage.textContent = "";
    try {
      await window.mapperGroups.merge([...picked]);
      picked.clear(); // merged: the refresh that follows shows the new group
      selectedAll = false;
    } catch (e) {
      dupMessage.textContent = "Could not mark as duplicates: " + e.message;
    } finally {
      paintDupButton();
    }
  });

  document.addEventListener("mapper:listings", (event) => {
    listings = event.detail.listings;
    const visible = new Set(listings.map((l) => l.id));
    for (const id of [...picked]) if (!visible.has(id)) picked.delete(id);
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
