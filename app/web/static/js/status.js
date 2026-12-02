// Scrape status panel: last run, per-site result, "Scrape now" (polls until the run is over,
// then asks for the listings to be reloaded). Error texts come from scraped pages or network
// failures, so they are shown with textContent only.
(function () {
  const fmt = window.mapperFormat;
  const el = fmt.el;
  const summary = document.getElementById("run-summary");
  const sourceList = document.getElementById("run-sources");
  const button = document.getElementById("btn-scrape");
  const message = document.getElementById("run-message");
  const POLL_MS = 2000;
  const KNOWN_STATUS = ["running", "pending", "ok", "blocked", "failed"];

  let polling = false;

  function badge(status) {
    const cls = KNOWN_STATUS.includes(status) ? status : "other";
    return el("span", "badge st-" + cls, status);
  }

  function renderSource(row) {
    const item = el("li", "run-source");
    const head = el("div", "run-source-head");
    head.append(el("strong", "", row.source), " ", badge(row.status));
    item.appendChild(head);
    item.appendChild(
      el(
        "div",
        "run-counts",
        "found " + row.found + " · new " + row.new_count + " · price changes " +
          row.price_changed + " · removed " + row.removed
      )
    );
    if (row.error) item.appendChild(el("div", "run-error", row.error));
    if (row.blocked) {
      const a = el("a", "run-captcha", "Solve CAPTCHA");
      a.href = "/captcha/" + encodeURIComponent(row.source);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      item.appendChild(a);
    }
    return item;
  }

  function render(run) {
    summary.replaceChildren();
    sourceList.replaceChildren();
    if (run === null) {
      summary.textContent = "No scrape has run for this region yet.";
      return;
    }
    const when = run.finished_at || run.started_at;
    summary.append(
      el("span", "", (run.running ? "Started " : "Last run ") + fmt.dateTime(when) + " "),
      badge(run.running ? "running" : run.status),
      el("span", "run-trigger", " (" + run.trigger + ")")
    );
    for (const row of run.sources) sourceList.appendChild(renderSource(row));
  }

  // Returns the latest run (with its `running` flag) or null when there is none.
  async function fetchLatest() {
    // Asking the list first (on every call, since a run started a moment ago may not have its
    // row yet) keeps the console clean: 404s are logged as errors by the browser.
    // Only runs that scraped the region on screen count; the rows shown are that region's own.
    const region = "region=" + encodeURIComponent(window.mapperRegion.current);
    const list = await fetch("/api/runs?limit=1&" + region, { credentials: "same-origin" });
    if (!list.ok) throw new Error("Request failed (" + list.status + ")");
    if ((await list.json()).length === 0) return null;
    const response = await fetch("/api/runs/latest?" + region, { credentials: "same-origin" });
    if (response.status === 404) return null;
    if (!response.ok) throw new Error("Request failed (" + response.status + ")");
    return response.json();
  }

  // Which build is running: version and short commit, visible under the scrape button; the
  // hover title has the full commit and build time.
  // Fetched once: it cannot change without a restart (which reloads the page).
  async function showVersion() {
    const box = document.getElementById("build-version");
    try {
      const response = await fetch("/api/version", { credentials: "same-origin" });
      if (!response.ok) return;
      const info = await response.json();
      box.textContent = "Build " + info.version + " · " + info.commit.slice(0, 7);
      box.title = "commit " + info.commit + ", built " + info.built_at;
    } catch (e) {
      // The version is a nicety; the rest of the panel must not depend on it.
    }
  }

  // Banner on top of the page while a blocked site waits for a human. Site and host come from
  // our own source list / scraped URLs, so they go through textContent like everything else.
  async function refreshBanner() {
    const banner = document.getElementById("captcha-banner");
    try {
      const response = await fetch("/api/captcha", { credentials: "same-origin" });
      if (!response.ok) return;
      const pending = await response.json();
      banner.replaceChildren();
      banner.hidden = pending.length === 0;
      for (const solve of pending) {
        const a = el("a", "", "Solve CAPTCHA");
        a.href = "/captcha/" + encodeURIComponent(solve.site);
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        banner.append(
          el("strong", "", solve.site),
          " is blocked (" + solve.host + ") and waits for you: ",
          a,
          " · " + Math.ceil(solve.seconds_left / 60) + " min left "
        );
      }
    } catch (e) {
      // The banner is a convenience; the run panel still shows the blocked source.
    }
  }

  async function refresh() {
    refreshBanner();
    try {
      const run = await fetchLatest();
      render(run);
      return run;
    } catch (e) {
      summary.textContent = "Could not load run status: " + e.message;
      return null;
    }
  }

  // Poll while a run is in progress; when it ends, reload the listings once.
  async function pollUntilDone() {
    if (polling) return;
    polling = true;
    button.disabled = true;
    try {
      // Right after "Scrape now" the worker may not have created its run row yet, so a missing
      // run is retried a few times instead of ending the polling (and with it the banner).
      let missing = 0;
      for (;;) {
        const run = await refresh();
        if (!run && ++missing > 5) break;
        if (run && !run.running) break;
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      }
    } finally {
      polling = false;
      button.disabled = false;
      document.dispatchEvent(new Event("mapper:refresh"));
    }
  }

  button.addEventListener("click", async () => {
    message.textContent = "";
    button.disabled = true;
    try {
      // The browser adds the Origin header to this POST, which the server's CSRF check needs.
      const response = await fetch("/api/runs", { method: "POST", credentials: "same-origin" });
      if (response.status === 409) {
        message.textContent = "A run is already in progress.";
      } else if (!response.ok) {
        message.textContent = "Could not start the run (" + response.status + ").";
        button.disabled = false;
        return;
      }
    } catch (e) {
      message.textContent = "Could not start the run: " + e.message;
      button.disabled = false;
      return;
    }
    pollUntilDone();
  });

  // Another region was picked, or a one-region scrape was started from the activation hint.
  document.addEventListener("mapper:region-changed", refresh);
  document.addEventListener("mapper:scrape-started", pollUntilDone);

  showVersion();
  window.mapperRegion.ready
    .then(refresh)
    .then((run) => {
      if (run && run.running) pollUntilDone();
    })
    .catch(() => {});
})();
