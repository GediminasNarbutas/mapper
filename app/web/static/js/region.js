// Region picker: which main city area is targeted (Palanga, Neringa, Vilnius, ...).
// It owns `window.mapperRegion`: the other scripts read `.current` (a key like "kaunas") and wait
// for `.ready` before their first request. Switching a region tells the server (which remembers
// it), then announces "mapper:region-changed" so the area, the listings and the scrape status
// all reload for the new region. The region is also kept in the URL (?region=kaunas); on load the
// URL wins over what the server remembers.
window.mapperRegion = (function () {
  const select = document.getElementById("region");
  const activeBox = document.getElementById("region-active");
  const hint = document.getElementById("region-hint");
  const hintText = document.getElementById("region-hint-text");
  const hintScrape = document.getElementById("region-hint-scrape");
  const hintClose = document.getElementById("region-hint-close");
  const status = document.getElementById("status");

  const state = { current: null, regions: [], ready: null };

  async function api(method, path, body) {
    const options = { method: method, credentials: "same-origin", headers: {} };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    let data = null;
    try {
      data = await response.json();
    } catch (e) {
      // non-JSON body
    }
    if (!response.ok) {
      const detail = data && data.detail;
      const error = new Error(typeof detail === "string" ? detail : "Request failed (" + response.status + ")");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function info(key) {
    return state.regions.find((r) => r.key === key);
  }

  function say(message, kind) {
    status.textContent = message;
    status.className = kind || "";
  }

  function setUrl(key) {
    const params = new URLSearchParams(window.location.search);
    params.set("region", key);
    window.history.replaceState(null, "", "?" + params.toString());
  }

  function paintControls() {
    const region = info(state.current);
    select.value = state.current;
    activeBox.checked = Boolean(region && region.active);
    activeBox.disabled = false;
  }

  function showHint(key) {
    const region = info(key);
    hintText.textContent =
      (region ? region.name + " activated" : "Region activated") +
      " — it will be scraped in the next daily run. Scrape now?";
    hint.hidden = false;
    hint.dataset.region = key;
  }

  function hideHint() {
    hint.hidden = true;
    delete hint.dataset.region;
  }

  // Select `key` on the server (first selection activates it), then announce the change.
  async function choose(key, announce) {
    const result = await api("PUT", "/api/regions/selected", { region: key });
    const region = info(key);
    if (region) {
      region.active = result.active;
      region.has_area = true;
    }
    state.current = key;
    setUrl(key);
    paintControls();
    hideHint();
    if (result.newly_activated) showHint(key);
    if (announce) {
      document.dispatchEvent(
        new CustomEvent("mapper:region-changed", { detail: { region: key, area: result.area } })
      );
    }
    return result;
  }

  select.addEventListener("change", async () => {
    const previous = state.current;
    select.disabled = true;
    try {
      await choose(select.value, true);
    } catch (e) {
      select.value = previous;
      say("Could not switch region: " + e.message, "error");
    } finally {
      select.disabled = false;
    }
  });

  activeBox.addEventListener("change", async () => {
    const wanted = activeBox.checked;
    activeBox.disabled = true;
    try {
      await api("PUT", "/api/regions/" + encodeURIComponent(state.current) + "/active", { active: wanted });
      info(state.current).active = wanted;
      say(
        (info(state.current).name) + (wanted ? " will be scraped daily." : " is no longer scraped daily."),
        "ok"
      );
    } catch (e) {
      activeBox.checked = !wanted; // the server refused (e.g. last active region): show the truth
      say(e.message, "error");
    } finally {
      activeBox.disabled = false;
    }
  });

  hintClose.addEventListener("click", hideHint);
  hintScrape.addEventListener("click", async () => {
    const key = hint.dataset.region;
    if (!key) return;
    hintScrape.disabled = true;
    try {
      // The browser adds the Origin header to this POST (the server's CSRF check needs it).
      const response = await fetch("/api/runs?region=" + encodeURIComponent(key), {
        method: "POST",
        credentials: "same-origin",
      });
      if (response.status === 409) {
        say("A run is already in progress, or this region is switched off.", "error");
      } else if (!response.ok) {
        say("Could not start the run (" + response.status + ").", "error");
      } else {
        hideHint();
        document.dispatchEvent(new Event("mapper:scrape-started"));
      }
    } catch (e) {
      say("Could not start the run: " + e.message, "error");
    } finally {
      hintScrape.disabled = false;
    }
  });

  // The area editor locks the picker while a polygon is being edited.
  document.addEventListener("mapper:editing", (event) => {
    select.disabled = event.detail.on;
    activeBox.disabled = event.detail.on;
  });

  state.ready = (async function init() {
    state.regions = await api("GET", "/api/regions");
    for (const region of state.regions) {
      const option = document.createElement("option");
      option.value = region.key;
      option.textContent = region.name;
      select.appendChild(option);
    }
    const selected = state.regions.find((r) => r.selected);
    const wanted = new URLSearchParams(window.location.search).get("region");
    const key = info(wanted) ? wanted : selected ? selected.key : state.regions[0].key;
    state.current = key;
    if (!selected || selected.key !== key) {
      // The URL names another region than the server remembers: make the server agree.
      try {
        await choose(key, false);
      } catch (e) {
        say("Could not select region: " + e.message, "error");
      }
    } else {
      setUrl(key);
    }
    paintControls();
    return key;
  })();
  state.ready.catch((e) => say("Could not load regions: " + e.message, "error"));

  return {
    get current() {
      return state.current;
    },
    info,
    get regions() {
      return state.regions;
    },
    ready: state.ready,
  };
})();
