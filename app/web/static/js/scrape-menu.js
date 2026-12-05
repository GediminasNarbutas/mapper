// "Scrape now" with a choice of regions and sources (a native <details> with checkboxes).
// By default only the region on screen is ticked and every source is. Clicking the button asks
// the server to scrape exactly what is ticked, then tells status.js (mapper:scrape-started) to
// start polling. All labels are set with textContent, never as HTML.
(function () {
  const menu = document.getElementById("scrape-menu");
  const regionBox = document.getElementById("scrape-regions");
  const sourceBox = document.getElementById("scrape-sources");
  const button = document.getElementById("btn-scrape");
  const message = document.getElementById("run-message");

  const pickedRegions = new Set(); // region keys that are ticked
  const unpickedSources = new Set(); // sources the user unticked (new ones start ticked)
  let sources = []; // enabled sources from GET /api/sources

  function checkbox(text, checked, onChange) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = checked;
    input.addEventListener("change", () => onChange(input.checked));
    label.append(input, " " + text);
    return label;
  }

  // Only sources that cover at least one ticked region can do anything, so only those are offered.
  function visibleSources() {
    return sources.filter((s) => s.regions.some((key) => pickedRegions.has(key)));
  }

  function renderSources() {
    const visible = visibleSources();
    const allTicked = visible.length > 0 && visible.every((s) => !unpickedSources.has(s.name));
    const heading = document.createElement("legend");
    heading.textContent = "Sources";
    sourceBox.replaceChildren(heading);
    if (visible.length === 0) {
      const none = document.createElement("p");
      none.className = "scrape-empty";
      none.textContent = "No source covers the ticked regions.";
      sourceBox.append(none);
      return;
    }
    sourceBox.append(
      checkbox("All sources", allTicked, (on) => {
        for (const s of visible) {
          if (on) unpickedSources.delete(s.name);
          else unpickedSources.add(s.name);
        }
        renderSources();
      })
    );
    for (const s of visible) {
      const text = s.name + (s.region_agnostic ? " (national crawl)" : "");
      sourceBox.append(
        checkbox(text, !unpickedSources.has(s.name), (on) => {
          if (on) unpickedSources.delete(s.name);
          else unpickedSources.add(s.name);
          renderSources(); // keeps the "All sources" box truthful
        })
      );
    }
  }

  function renderRegions() {
    const heading = document.createElement("legend");
    heading.textContent = "Regions";
    regionBox.replaceChildren(heading);
    for (const region of window.mapperRegion.regions) {
      // A region switched off for the daily run can still be scraped once from here.
      const text = region.name + (region.active ? "" : " (not in daily scrape)");
      regionBox.append(
        checkbox(text, pickedRegions.has(region.key), (on) => {
          if (on) pickedRegions.add(region.key);
          else pickedRegions.delete(region.key);
          renderSources();
        })
      );
    }
  }

  // The default choice is the region on screen only.
  function resetToCurrentRegion() {
    pickedRegions.clear();
    unpickedSources.clear();
    pickedRegions.add(window.mapperRegion.current);
    renderRegions();
    renderSources();
  }

  // The query string for what is ticked, or null (with a message) if nothing can be scraped.
  function buildQuery() {
    const regions = [...pickedRegions];
    if (regions.length === 0) {
      message.textContent = "Tick at least one region.";
      return null;
    }
    const visible = visibleSources();
    const chosen = visible.filter((s) => !unpickedSources.has(s.name));
    if (chosen.length === 0) {
      message.textContent = "Tick at least one source.";
      return null;
    }
    const params = new URLSearchParams({ regions: regions.join(",") });
    // Leaving `sources` out means "all sources", which is what an untouched menu asks for.
    if (chosen.length < visible.length) params.set("sources", chosen.map((s) => s.name).join(","));
    return params.toString();
  }

  async function errorText(response) {
    try {
      const body = await response.json();
      if (typeof body.detail === "string") return body.detail;
    } catch (e) {
      // not JSON: fall through to the status code
    }
    return "Could not start the run (" + response.status + ").";
  }

  button.addEventListener("click", async () => {
    message.textContent = "";
    const query = buildQuery();
    if (query === null) return;
    button.disabled = true;
    try {
      // The browser adds the Origin header to this POST, which the server's CSRF check needs.
      const response = await fetch("/api/runs?" + query, {
        method: "POST",
        credentials: "same-origin",
      });
      if (response.status === 409) {
        message.textContent = "A run is already in progress.";
      } else if (!response.ok) {
        message.textContent = await errorText(response);
        button.disabled = false;
        return;
      }
    } catch (e) {
      message.textContent = "Could not start the run: " + e.message;
      button.disabled = false;
      return;
    }
    menu.open = false;
    document.dispatchEvent(new Event("mapper:scrape-started"));
  });

  document.addEventListener("mapper:region-changed", resetToCurrentRegion);

  (async function init() {
    await window.mapperRegion.ready;
    try {
      const response = await fetch("/api/sources", { credentials: "same-origin" });
      if (!response.ok) throw new Error("Request failed (" + response.status + ")");
      sources = (await response.json()).filter((s) => s.enabled);
    } catch (e) {
      message.textContent = "Could not load the source list: " + e.message;
    }
    resetToCurrentRegion();
  })().catch(() => {});
})();
