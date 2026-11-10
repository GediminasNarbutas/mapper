// Filter panel. It is the one place that fetches /api/listings: it announces the result with a
// "mapper:listings" event that the map and the list both listen to. The filter state lives in
// the URL query string, so a refresh (or a bookmark) keeps the same view.
(function () {
  const form = document.getElementById("filter-form");
  const sourceBox = document.getElementById("filter-sources");
  const message = document.getElementById("filter-message");
  const TEXT_FIELDS = ["price_min", "price_max", "area_min", "area_max", "plot_min", "plot_max"];
  const DEBOUNCE_MS = 250;

  let timer = null;
  let inflight = null; // AbortController of the running fetch, so a stale answer never wins

  // ---- state <-> form <-> URL -------------------------------------------------------------

  function readUrl() {
    const params = new URLSearchParams(window.location.search);
    for (const name of TEXT_FIELDS) form.elements[name].value = params.get(name) || "";
    const status = params.get("status");
    form.elements.status.value = ["new", "price_dropped", "removed", "not_ignored", "ignored"].includes(status) ? status : "all";
    const types = params.getAll("type");
    for (const box of form.querySelectorAll("input[name=type]")) box.checked = types.includes(box.value);
    return new Set(params.getAll("source"));
  }

  // Query parameters for the current form. Unchecked-all means "no restriction".
  function toParams() {
    const params = new URLSearchParams();
    // The region on screen: part of the URL (bookmarks, reload) and of the listings request.
    if (window.mapperRegion.current) params.set("region", window.mapperRegion.current);
    for (const name of TEXT_FIELDS) {
      const value = form.elements[name].value.trim();
      if (value !== "") params.set(name, value);
    }
    for (const box of form.querySelectorAll("input[name=type]:checked")) params.append("type", box.value);
    for (const box of sourceBox.querySelectorAll("input[name=source]:checked")) {
      params.append("source", box.value);
    }
    if (form.elements.status.value !== "all") params.set("status", form.elements.status.value);
    return params;
  }

  // ---- fetching ---------------------------------------------------------------------------

  async function load() {
    const params = toParams();
    const query = params.toString();
    window.history.replaceState(null, "", query ? "?" + query : window.location.pathname);
    // "New" is relative to this browser's last visit, which the server cannot know.
    if (params.get("status") === "new") params.set("since", window.mapperVisit.get());

    if (inflight) inflight.abort();
    inflight = new AbortController();
    try {
      const response = await fetch("/api/listings?" + params.toString(), {
        credentials: "same-origin",
        signal: inflight.signal,
      });
      if (!response.ok) {
        let detail = "Request failed (" + response.status + ")";
        try {
          const body = await response.json();
          if (typeof body.detail === "string") detail = body.detail;
        } catch (e) {
          // keep the generic text
        }
        message.textContent = detail;
        return;
      }
      message.textContent = "";
      const listings = await response.json();
      document.dispatchEvent(new CustomEvent("mapper:listings", { detail: { listings } }));
    } catch (e) {
      if (e.name !== "AbortError") message.textContent = "Could not load listings: " + e.message;
    }
  }

  function loadSoon() {
    clearTimeout(timer);
    timer = setTimeout(load, DEBOUNCE_MS);
  }

  // ---- wiring -----------------------------------------------------------------------------

  async function buildSourceBoxes(selected) {
    try {
      const response = await fetch("/api/sources", { credentials: "same-origin" });
      if (!response.ok) return;
      for (const source of await response.json()) {
        const label = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.name = "source";
        box.value = source.name;
        box.checked = selected.has(source.name);
        label.append(box, " " + source.name);
        if (!source.enabled) label.title = "Disabled in SOURCES";
        sourceBox.appendChild(label);
      }
    } catch (e) {
      // no source filter, the rest still works
    }
  }

  form.addEventListener("submit", (event) => event.preventDefault());
  form.addEventListener("input", loadSoon);
  form.addEventListener("change", loadSoon);
  document.getElementById("btn-reset").addEventListener("click", () => {
    form.reset();
    for (const box of sourceBox.querySelectorAll("input")) box.checked = false;
    load();
  });
  // Other scripts ask for a refetch (area saved, scrape finished, "mark all seen").
  document.addEventListener("mapper:refresh", load);

  // A new region: drop the old region's pins right away, then load the new region's listings.
  document.addEventListener("mapper:region-changed", () => {
    document.dispatchEvent(new CustomEvent("mapper:listings", { detail: { listings: [] } }));
    load();
  });

  buildSourceBoxes(readUrl())
    .then(() => window.mapperRegion.ready)
    .then(load)
    .catch(() => {}); // region.js already shows why the regions could not load
})();
