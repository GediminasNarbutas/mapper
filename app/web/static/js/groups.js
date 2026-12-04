// Manual duplicate decisions client: merge listings into one property, or split one out of its
// group. The server stores the decision so later scrape runs keep it. On success this announces
// "mapper:refresh" (refetch = source of truth). On failure it throws an Error with the server's
// message.
window.mapperGroups = (function () {
  async function post(url, body) {
    const options = {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
    };
    if (body !== undefined) options.body = JSON.stringify(body);
    const response = await fetch(url, options);
    if (!response.ok) {
      let detail = "Request failed (" + response.status + ")";
      try {
        const data = await response.json();
        if (typeof data.detail === "string") detail = data.detail;
      } catch (e) {
        // keep the generic text
      }
      throw new Error(detail);
    }
    document.dispatchEvent(new Event("mapper:refresh"));
  }

  function merge(ids) {
    return post("/api/listings/duplicates", { ids: ids });
  }

  function split(id) {
    return post("/api/listings/" + encodeURIComponent(id) + "/split");
  }

  return { merge, split };
})();
