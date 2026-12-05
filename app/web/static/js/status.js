// Scrape status panel: last run, per-site result, and polling while a run is in progress
// (started by scrape-menu.js or the region hint), then asks for the listings to be reloaded.
// Error texts come from scraped pages or network failures, so they are shown with textContent only.
(function () {
  const fmt = window.mapperFormat;
  const el = fmt.el;
  const summary = document.getElementById("run-summary");
  const sourceList = document.getElementById("run-sources");
  const button = document.getElementById("btn-scrape");
  const stopButton = document.getElementById("btn-stop-scrape");
  const message = document.getElementById("run-message");
  const progressBox = document.getElementById("run-progress");
  const progressBar = document.getElementById("run-progress-bar");
  const progressText = document.getElementById("run-progress-text");
  const POLL_MS = 2000;
  const KNOWN_STATUS = ["running", "pending", "ok", "blocked", "failed", "stopped"];

  // site -> secret link token of its pending solve (from the password-authenticated list). The
  // token goes into the URL fragment (#t=), which is never sent to the server or logged.
  let linkTokens = {};

  function solveLink(site, token) {
    return "/captcha/" + encodeURIComponent(site) + (token ? "#t=" + encodeURIComponent(token) : "");
  }

  // Highest bar fraction shown for the run being displayed (see renderProgress).
  let shownRunId = null;
  let shownFraction = 0;

  let polling = false;
  let stopping = false; // a stop was sent; the run ends after its current page

  // Shown instead of the raw status for the two in-flight states.
  const STATUS_LABEL = { pending: "waiting", running: "scraping…" };

  function badge(status) {
    const cls = KNOWN_STATUS.includes(status) ? status : "other";
    return el("span", "badge st-" + cls, STATUS_LABEL[status] || status);
  }

  function regionName(key) {
    const known = window.mapperRegion.regions.find((r) => r.key === key);
    return known ? known.name : key;
  }

  // `pending` = sites whose solve window is open right now (GET /api/captcha), `running` = is
  // the run still going. A "Solve CAPTCHA" link only makes sense while a solve is pending; for
  // a blocked row without one the panel says why instead.
  function renderSource(row, pending, running) {
    const item = el("li", "run-source");
    const head = el("div", "run-source-head");
    head.append(el("strong", "", row.source));
    if (row.region) head.append(" ", el("span", "run-region", regionName(row.region)));
    head.append(" ", badge(row.status));
    item.appendChild(head);
    // A job that has not finished has no counts yet (the live numbers are in the progress line).
    if (row.status === "pending" || row.status === "running") return item;
    item.appendChild(
      el(
        "div",
        "run-counts",
        "found " + row.found + " · new " + row.new_count + " · price changes " +
          row.price_changed + " · removed " + row.removed +
          (row.links_gone > 0 ? " · links gone " + row.links_gone : "")
      )
    );
    if (row.error) item.appendChild(el("div", "run-error", row.error));
    if (row.blocked && pending.includes(row.source)) {
      const a = el("a", "run-captcha", "Solve CAPTCHA");
      a.href = solveLink(row.source, linkTokens[row.source]);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      item.appendChild(a);
    } else if (row.blocked && running) {
      item.appendChild(el("div", "run-captcha-note", "waiting for the CAPTCHA window…"));
    } else if (row.blocked && !(row.error || "").includes("CAPTCHA")) {
      // A stored error that already explains the failed solve is not repeated.
      item.appendChild(el("div", "run-captcha-note", "CAPTCHA not solved in this run"));
    }
    return item;
  }

  // The bar and the line under the summary while a run is going. `progress` is the server's
  // snapshot, or null in the moment between pressing "Scrape now" and the worker's first plan.
  function renderProgress(progress) {
    progressBox.hidden = false;
    if (!progress) {
      progressBar.removeAttribute("value"); // no value = the browser's "busy" animation
      progressText.textContent = "starting…";
      return;
    }
    // The job in progress counts partly: list pages loaded of the cap, or listing pages opened
    // of the link-check targets. The cap is an upper bound (a crawl often stops early), so the
    // partial is held below a full step. Re-scrapes after a CAPTCHA and link checks are extra
    // steps the server adds to the bar (extra_*), so it is not full while they are ahead.
    const now = progress.current;
    let partial = 0;
    if (now && now.phase === "checking_links") {
      partial = now.links_total ? Math.min(now.links_checked / now.links_total, 0.9) : 0;
    } else if (now && now.max_pages) {
      partial = Math.min(now.page / now.max_pages, 0.9);
    }
    const steps = progress.total + (progress.extra_total || 0);
    const finished = progress.done + (progress.extra_done || 0);
    progressBar.max = Math.max(steps, 1);
    // Never backwards within a run: a later poll may report fewer pages (next job, next phase),
    // or a larger max (a CAPTCHA re-scrape was added). The fraction is remembered, not the value.
    if (shownRunId !== progress.run_id) {
      shownRunId = progress.run_id;
      shownFraction = 0;
    }
    shownFraction = Math.max(shownFraction, Math.min(finished + partial, progressBar.max) / progressBar.max);
    progressBar.value = shownFraction * progressBar.max;
    const parts = [];
    if (progress.finishing) {
      progressBar.value = progressBar.max;
      parts.push("finishing…");
    } else {
      const checking = now && now.phase === "checking_links";
      const rescrape = now && now.phase === "rescrape"; // CAPTCHA solved, site scraped again
      if (!rescrape) parts.push(progress.done + " of " + progress.total + " sources");
      if (progress.stopping) {
        parts.push("stopping…");
      } else if (progress.waiting_captcha.length > 0) {
        parts.push("waiting for CAPTCHA: " + progress.waiting_captcha.join(", "));
      }
      if (checking && !progress.stopping) {
        // The link check of a source (after its last region): opens the listing pages one by one.
        parts.push(now.source + ": checking links " + now.links_checked + "/" + now.links_total);
      } else if (now && !progress.stopping) {
        let line = (rescrape ? "re-scraping " : "now: ") + now.source;
        if (now.region) line += " (" + regionName(now.region) + ")";
        if (rescrape) line += " after CAPTCHA";
        const pageText = "page " + now.page + "/" + now.max_pages;
        if (now.page > 0 && !rescrape) line += " " + pageText;
        parts.push(line);
        if (now.page > 0 && rescrape) parts.push(pageText);
        parts.push(now.listings + " listings");
      }
    }
    progressText.textContent = parts.join(" · ");
  }

  // `running`: a run is in progress anywhere. `progress`: its snapshot (null until it has a plan).
  // The run shown is the newest one that scraped the region on screen; it is not the running one
  // when the scrape is for another region, and then it is labelled as the last run.
  function render(run, pending, progress, running) {
    summary.replaceChildren();
    sourceList.replaceChildren();
    progressBox.hidden = true;
    // The phone's Scrape tab shows a dot while a run is going (see app.css).
    document.body.classList.toggle("scrape-running", !!running);
    if (running) renderProgress(progress);
    if (run === null) {
      summary.textContent = "No scrape has run for this region yet.";
      return;
    }
    const own = running && (!progress || progress.run_id === run.id);
    const when = run.finished_at || run.started_at;
    summary.append(
      el("span", "", (own ? "Started " : "Last run ") + fmt.dateTime(when) + " "),
      badge(own ? "running" : run.status),
      el("span", "run-trigger", " (" + run.trigger + ")")
    );
    if (running && !progress) {
      // Still the previous run: its rows would look like results of this run.
      return;
    }
    if (running && !own) {
      summary.append(el("div", "run-note", "scraping another region right now"));
    }
    for (const row of run.sources) {
      sourceList.appendChild(renderSource(row, pending, own));
    }
  }

  async function getJson(path) {
    const response = await fetch(path, { credentials: "same-origin" });
    if (response.status === 404) return null;
    if (!response.ok) throw new Error("Request failed (" + response.status + ")");
    return response.json();
  }

  // What to show and whether a run is going on: { shown, running, exists }.
  //   shown   - the newest run that scraped the region on screen (null if none), with its rows;
  //   running - is ANY run in progress; decided from the newest run of all regions, because a
  //             run for another region (started from the scrape menu) must keep polling alive;
  //   exists  - is there any run row at all (a run started a moment ago may not have one yet).
  async function fetchLatest() {
    // Asking the list first (on every call) keeps the console clean: 404s are logged as errors
    // by the browser.
    const everywhere = await getJson("/api/runs?limit=1");
    if (everywhere.length === 0) return { shown: null, running: false, exists: false };
    const region = "region=" + encodeURIComponent(window.mapperRegion.current);
    const scoped = await getJson("/api/runs?limit=1&" + region);
    const shown = scoped.length === 0 ? null : await getJson("/api/runs/latest?" + region);
    const live = shown || (await getJson("/api/runs/latest"));
    return { shown, running: live.running, progress: live.progress, exists: true };
  }

  // Which build is running: version and short commit in the top bar; the hover title has the
  // full commit and build time.
  // Fetched once: it cannot change without a restart (which reloads the page).
  async function showVersion() {
    const box = document.getElementById("build-version");
    try {
      const response = await fetch("/api/version", { credentials: "same-origin" });
      if (!response.ok) return;
      const info = await response.json();
      box.textContent = "v" + info.version + " · " + info.commit.slice(0, 7);
      box.title = "commit " + info.commit + ", built " + info.built_at;
    } catch (e) {
      // The version is a nicety; the rest of the panel must not depend on it.
    }
  }

  // Pending solves: [{site, host, seconds_left}], or null when they could not be loaded.
  async function fetchPending() {
    try {
      const response = await fetch("/api/captcha", { credentials: "same-origin" });
      if (!response.ok) return null;
      const pending = await response.json();
      linkTokens = {};
      for (const solve of pending) linkTokens[solve.site] = solve.link_token;
      return pending;
    } catch (e) {
      return null; // the run panel still shows the blocked source
    }
  }

  // Banner on top of the page while a blocked site waits for a human. Site and host come from
  // our own source list / scraped URLs, so they go through textContent like everything else.
  function showBanner(pending) {
    if (pending === null) return;
    const banner = document.getElementById("captcha-banner");
    banner.replaceChildren();
    banner.hidden = pending.length === 0;
    for (const solve of pending) {
      const a = el("a", "", "Solve CAPTCHA");
      a.href = solveLink(solve.site, linkTokens[solve.site]);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      banner.append(
        el("strong", "", solve.site),
        " is blocked (" + solve.host + ") and waits for you: ",
        a,
        " · " + Math.ceil(solve.seconds_left / 60) + " min left "
      );
    }
  }

  async function refresh() {
    // One /api/captcha fetch per refresh feeds both the banner and the per-row links.
    const pendingRequest = fetchPending();
    try {
      const latest = await fetchLatest();
      const pending = await pendingRequest;
      showBanner(pending);
      const sites = (pending || []).map((solve) => solve.site);
      render(latest.shown, sites, latest.progress, latest.running);
      return latest;
    } catch (e) {
      showBanner(await pendingRequest);
      summary.textContent = "Could not load run status: " + e.message;
      return null;
    }
  }

  // Poll while a run is in progress; when it ends, reload the listings once.
  async function pollUntilDone() {
    if (polling) return;
    polling = true;
    button.disabled = true;
    // Feedback at once; the first poll replaces it with real numbers.
    document.body.classList.add("scrape-running");
    progressBox.hidden = false;
    progressBar.removeAttribute("value");
    progressText.textContent = "starting…";
    try {
      // Right after "Scrape now" the worker may not have created its run row yet, so a missing
      // run is retried a few times instead of ending the polling (and with it the banner).
      let missing = 0;
      for (;;) {
        const latest = await refresh();
        stopButton.hidden = !(latest && latest.running);
        if ((!latest || !latest.exists) && ++missing > 5) break;
        if (latest && latest.exists && !latest.running) break;
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      }
    } finally {
      polling = false;
      button.disabled = false;
      stopButton.hidden = true;
      stopButton.disabled = false;
      document.body.classList.remove("scrape-running");
      if (stopping) message.textContent = "";
      stopping = false;
      document.dispatchEvent(new Event("mapper:refresh"));
    }
  }

  // "Stop scrape": asks the server to stop; the run finishes its current page first, so the
  // button stays disabled with a hint until polling sees the run end.
  stopButton.addEventListener("click", async () => {
    if (!window.confirm("Stop the running scrape? Sites already finished keep their results.")) {
      return;
    }
    stopButton.disabled = true;
    try {
      // The browser adds the Origin header to this POST, which the server's CSRF check needs.
      const response = await fetch("/api/runs/stop", {
        method: "POST",
        credentials: "same-origin",
      });
      // 409: the run ended meanwhile; polling notices that by itself.
      if (response.ok || response.status === 409) {
        stopping = true;
        message.textContent = "Stopping… (finishes the current page)";
      } else {
        stopButton.disabled = false;
        message.textContent = "Could not stop the run (" + response.status + ").";
      }
    } catch (e) {
      stopButton.disabled = false;
      message.textContent = "Could not stop the run: " + e.message;
    }
  });

  // The "Scrape now" click itself is handled by scrape-menu.js (it knows what was ticked).
  // Another region was picked, or a one-region scrape was started from the activation hint.
  document.addEventListener("mapper:region-changed", refresh);
  document.addEventListener("mapper:scrape-started", pollUntilDone);

  showVersion();
  window.mapperRegion.ready
    .then(refresh)
    .then((latest) => {
      if (latest && latest.running) pollUntilDone();
    })
    .catch(() => {});
})();
