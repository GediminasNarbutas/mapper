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

  return { set };
})();
