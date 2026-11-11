// "New since last visit": a per-browser timestamp in localStorage. Listings first seen after it
// are drawn as new. It only moves when the user presses "Mark all seen" (and is set once on the
// very first visit, so a fresh browser does not see everything as new).
window.mapperVisit = (function () {
  const KEY = "mapper.lastVisit";
  let lastVisit = new Date().toISOString(); // fallback when localStorage is unavailable

  // localStorage can throw (private windows, blocked site data), so every access is guarded.
  try {
    const stored = window.localStorage.getItem(KEY);
    if (stored && !isNaN(new Date(stored).getTime())) {
      lastVisit = stored;
    } else {
      window.localStorage.setItem(KEY, lastVisit);
    }
  } catch (e) {
    // keep the in-memory fallback
  }

  function get() {
    return lastVisit;
  }

  function isNew(listing) {
    return new Date(listing.first_seen).getTime() > new Date(lastVisit).getTime();
  }

  function markAllSeen() {
    lastVisit = new Date().toISOString();
    try {
      window.localStorage.setItem(KEY, lastVisit);
    } catch (e) {
      // in-memory only
    }
    document.dispatchEvent(new Event("mapper:refresh"));
  }

  document.getElementById("btn-seen").addEventListener("click", markAllSeen);

  return { get, isNew, markAllSeen };
})();
