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
      // The solve page itself arrives with the CAPTCHA milestone; until then this may 404.
      const a = el("a", "run-captcha", "Solve CAPTCHA (page not available yet)");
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
      summary.textContent = "No scrape has run yet.";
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
    if (!polling) {
      // /api/runs/latest answers 404 when no run exists, which the browser logs as an error.
      // Asking the list first keeps the console clean on a fresh install.
      const list = await fetch("/api/runs?limit=1", { credentials: "same-origin" });
      if (!list.ok) throw new Error("Request failed (" + list.status + ")");
      if ((await list.json()).length === 0) return null;
    }
    const response = await fetch("/api/runs/latest", { credentials: "same-origin" });
    if (response.status === 404) return null;
    if (!response.ok) throw new Error("Request failed (" + response.status + ")");
    return response.json();
  }

  async function refresh() {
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
      for (;;) {
        const run = await refresh();
        if (!run || !run.running) break;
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

  refresh().then((run) => {
    if (run && run.running) pollUntilDone();
  });
})();
