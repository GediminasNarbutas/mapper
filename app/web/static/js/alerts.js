// "Ignore price alerts" client: one PUT per toggle, shared by the popup button and the list
// rows. The server applies it to the whole duplicate group. On success it announces
// "mapper:alerts-changed" (immediate repaint of the pin/row) and then "mapper:refresh" (refetch,
// which is the source of truth, including the Show filter).
window.mapperAlerts = (function () {
  async function set(id, ignored) {
    const response = await fetch("/api/listings/" + encodeURIComponent(id) + "/price-alerts", {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ignored: ignored }),
    });
    if (!response.ok) {
      let detail = "Request failed (" + response.status + ")";
      try {
        const body = await response.json();
        if (typeof body.detail === "string") detail = body.detail;
      } catch (e) {
        // keep the generic text
      }
      throw new Error(detail);
    }
    document.dispatchEvent(new CustomEvent("mapper:alerts-changed", { detail: { id, ignored } }));
    document.dispatchEvent(new Event("mapper:refresh"));
  }

  // Many listings at once (the list's "Select all" + "Turn alerts off/on"). The server takes at
  // most BULK_CHUNK ids per request and each request is all-or-nothing; a bigger selection is
  // sent as several. Resolves to how many listings existed. One refetch at the end.
  const BULK_CHUNK = 2000;
  async function setMany(ids, ignored) {
    let updated = 0;
    try {
      for (let i = 0; i < ids.length; i += BULK_CHUNK) {
        const response = await fetch("/api/listings/price-alerts", {
          method: "PUT",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ids: ids.slice(i, i + BULK_CHUNK), ignored: ignored }),
        });
        if (!response.ok) {
          let detail = "Request failed (" + response.status + ")";
          try {
            const body = await response.json();
            if (typeof body.detail === "string") detail = body.detail;
          } catch (e) {
            // keep the generic text
          }
          throw new Error(detail);
        }
        updated += (await response.json()).updated;
      }
    } finally {
      // Also after a partial failure: show what really changed.
      document.dispatchEvent(new Event("mapper:refresh"));
    }
    return updated;
  }

  return { set, setMany };
})();
