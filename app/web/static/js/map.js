// Creates the one shared Leaflet map (`window.mapperMap`) and draws the listing markers.
// Data arrives through the "mapper:listings" event (see filters.js); this file never fetches
// the list itself. All text shown in tooltips/popups is scraped, so it is only ever put into
// the page with textContent (via `el`), never as HTML.

// Leaflet normally guesses where its marker images live from the CSS file URL; being
// explicit avoids broken marker icons if that guess ever fails.
L.Icon.Default.imagePath = "/static/vendor/leaflet-1.9.4/images/";

// Rough middle of Kaunas (the default region); area.js re-centers on the polygon once loaded.
window.mapperMap = L.map("map").setView([54.8985, 23.9036], 12);

// OSM tile usage policy (https://operations.osmfoundation.org/policies/tiles/): visible
// attribution, the current single-host URL (no a/b/c subdomains), and a valid Referer.
// The app sends `Referrer-Policy: no-referrer` everywhere, which made OSM block every tile
// (403). So ONLY the tile <img> requests opt back in, sending just our origin
// (e.g. http://192.168.1.10:8080/), never page paths or query strings.
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  referrerPolicy: "strict-origin-when-cross-origin",
  attribution:
    '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
}).addTo(window.mapperMap);

window.mapperMarkers = (function () {
  const map = window.mapperMap;
  const fmt = window.mapperFormat;
  const el = fmt.el;
  const KNOWN_TYPES = ["apartment", "house", "land"]; // only these become CSS class names
  const TYPE_LABEL = { apartment: "Apartment", house: "House", land: "Land" };

  const cluster = L.markerClusterGroup({ showCoverageOnHover: false, maxClusterRadius: 45 });
  map.addLayer(cluster);

  const entries = new Map(); // listing id -> { marker, listing }

  // Look of a pin comes entirely from CSS classes (see app.css):
  // colour+shape = type, dashed hollow = approximate location, red badge = price drop,
  // yellow ring = new since last visit, faded = removed, muted + bell badge = price alerts ignored,
  // blue rim = location corrected by hand.
  function iconFor(listing) {
    const classes = ["pin"];
    if (KNOWN_TYPES.includes(listing.type)) classes.push("pin-" + listing.type);
    if (listing.geo_precision === "approx") classes.push("pin-approx");
    if (listing.location_manual) classes.push("pin-manual");
    if (listing.price_dropped) classes.push("pin-drop");
    if (window.mapperVisit.isNew(listing)) classes.push("pin-new");
    if (listing.removed_at) classes.push("pin-removed");
    // Badges are DOM nodes built with textContent; group_size is a server-side integer.
    const badges = [];
    // A group of duplicates (same property on several sites) is one pin with a "×N" badge.
    if (listing.group_size > 1) {
      classes.push("pin-group");
      badges.push(el("span", "pin-count", "×" + listing.group_size));
    }
    if (listing.price_alerts_ignored) {
      classes.push("pin-muted");
      badges.push(el("span", "pin-mute", "\u{1F515}"));
    }
    let badge = "";
    if (badges.length > 0) {
      badge = el("span", "pin-badges");
      badge.append(...badges);
    }
    // A finger needs a bigger target than a mouse: the pin box grows to 36px on touch screens
    // while the drawn pin stays 22px (CSS .pin-touch), so the map looks the same.
    if (window.mapperDevice.touch) classes.push("pin-touch");
    const box = window.mapperDevice.touch ? 36 : 22;
    return L.divIcon({
      className: classes.join(" "),
      html: badge, // empty or our own badge nodes: nothing scraped may ever go into a divIcon
      iconSize: [box, box],
      iconAnchor: [box / 2, box / 2],
    });
  }

  function link(listing) {
    if (!fmt.isHttps(listing.url)) return null; // the server already null-ed unsafe URLs
    const a = el("a", "card-link", "Open listing on " + listing.source);
    a.href = listing.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  // One line per site for a duplicate group: "source: price", linked when the URL is usable.
  function siblingLink(sibling) {
    const text = sibling.source + ": " + fmt.price(sibling.price);
    if (!fmt.isHttps(sibling.url)) return el("span", "card-link", text);
    const a = el("a", "card-link", text);
    a.href = sibling.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  // The card shown on hover (compact) and in the popup (same + links + price history).
  function buildCard(listing) {
    const card = el("div", "card");
    if (fmt.isThumbUrl(listing.thumbnail_url)) {
      const img = el("img", "card-thumb");
      img.src = listing.thumbnail_url;
      img.alt = "";
      img.loading = "lazy";
      card.appendChild(img);
    }
    const body = el("div", "card-body");
    const priceLine = el("div", "card-price", fmt.price(listing.price));
    if (listing.price_dropped) {
      priceLine.appendChild(el("span", "card-was", fmt.price(listing.previous_price)));
    }
    body.appendChild(priceLine);
    if (listing.title) body.appendChild(el("div", "card-title", listing.title));
    const facts = [TYPE_LABEL[listing.type] || "", fmt.size(listing)];
    if (listing.rooms !== null) facts.push(listing.rooms + " rooms");
    body.appendChild(el("div", "card-facts", facts.filter(Boolean).join(" · ")));
    if (listing.address) body.appendChild(el("div", "card-address", listing.address));
    const meta = [listing.group_size > 1 ? listing.group_sources.join(", ") : listing.source];
    if (listing.geo_precision === "approx") meta.push("approximate location");
    if (listing.location_manual) meta.push("location corrected");
    if (listing.removed_at) meta.push("removed");
    if (listing.price_alerts_ignored) meta.push("price alerts ignored");
    body.appendChild(el("div", "card-meta", meta.join(" · ")));
    // Why the daily link check took this ad off the list (only shown where the API sends it).
    if (listing.gone_reason) body.appendChild(el("div", "card-gone", "Link check: " + listing.gone_reason));
    card.appendChild(body);
    return card;
  }

  // "Ignore price alerts" / "Watch price alerts": mutes the whole duplicate group's price-drop
  // Discord alerts. The button always shows the action it will perform; failures are shown
  // under it and leave the state unchanged.
  function buildAlertToggle(listing) {
    const wrap = el("div", "card-alerts");
    const button = el("button", "alert-toggle");
    button.type = "button";
    const error = el("div", "error alert-error");
    error.setAttribute("role", "alert");
    function paint() {
      button.textContent = listing.price_alerts_ignored ? "Watch price alerts" : "Ignore price alerts";
      button.title = listing.price_alerts_ignored
        ? "Price-drop alerts are muted for this property. Click to turn them back on."
        : "Stop price-drop Discord alerts for this property (all sites).";
    }
    paint();
    button.addEventListener("click", async () => {
      button.disabled = true;
      error.textContent = "";
      try {
        await window.mapperAlerts.set(listing.id, !listing.price_alerts_ignored);
        paint(); // the alerts-changed event has already updated listing
      } catch (e) {
        error.textContent = "Could not change alert setting: " + e.message;
      } finally {
        button.disabled = false;
      }
    });
    wrap.append(button, error);
    return wrap;
  }

  // "Fix location": starts js/locate.js on this listing. Refusals (area being edited) show under it.
  function buildLocateButton(listing) {
    const wrap = el("div", "card-locate");
    const button = el("button", "locate-btn", "Fix location");
    button.type = "button";
    button.title = "Move this property's pin: type an address or drag it. Kept across scrapes.";
    const error = el("div", "error locate-error");
    error.setAttribute("role", "alert");
    button.addEventListener("click", () => {
      error.textContent = "";
      try {
        window.mapperLocate.start(listing);
      } catch (e) {
        error.textContent = e.message;
      }
    });
    wrap.append(button, error);
    return wrap;
  }

  // One line per ad of the property: its link plus "Not the same property", which splits that
  // ad out of the group for good (the server remembers it across scrape runs).
  function groupLine(sibling, error) {
    const row = el("div", "card-link-row");
    row.appendChild(siblingLink(sibling));
    if (sibling.gone_reason) row.appendChild(el("span", "card-gone", "Link check: " + sibling.gone_reason));
    const button = el("button", "split-btn", "Not the same property");
    button.type = "button";
    button.title = "Take this ad out of the group; automatic matching will not put it back.";
    button.addEventListener("click", async () => {
      button.disabled = true;
      error.textContent = "";
      try {
        await window.mapperGroups.split(sibling.id);
      } catch (e) {
        error.textContent = "Could not split: " + e.message;
        button.disabled = false;
      }
    });
    row.appendChild(button);
    return row;
  }

  function buildPopup(listing) {
    const card = buildCard(listing);
    const body = card.querySelector(".card-body");
    const links = el("div", "card-links");
    const own = link(listing);
    if (own) links.appendChild(own);
    body.appendChild(links);
    const splitError = el("div", "error split-error");
    splitError.setAttribute("role", "alert");
    body.appendChild(splitError);
    body.appendChild(buildAlertToggle(listing));
    body.appendChild(buildLocateButton(listing));
    const history = el("div", "card-history");
    body.appendChild(history);

    // Price history and sibling listings (same property on other sites) come from the detail
    // endpoint, fetched when the popup opens. The popup is usable before it arrives.
    fetch("/api/listings/" + encodeURIComponent(listing.id), { credentials: "same-origin" })
      .then((response) => (response.ok ? response.json() : null))
      .then((detail) => {
        if (!detail) return;
        if (detail.group.length > 1) {
          links.replaceChildren();
          for (const sibling of detail.group) links.appendChild(groupLine(sibling, splitError));
        }
        if (detail.price_history.length > 0) {
          history.appendChild(el("div", "card-history-title", "Price history"));
          const list = el("ul", "card-history-list");
          for (const point of detail.price_history) {
            list.appendChild(el("li", "", fmt.date(point.seen_at) + ": " + fmt.price(point.price)));
          }
          history.appendChild(list);
        }
        const popup = entries.get(listing.id) && entries.get(listing.id).marker.getPopup();
        if (popup) popup.update(); // content grew: re-fit the popup to it
      })
      .catch(() => {}); // popup just stays without history
    return card;
  }

  // The popup that is open right now (listing id), so a refetch can put it back: rebuilding the
  // markers closes it, which would be jarring right after pressing a button inside it.
  let openId = null;
  let rebuilding = false;
  map.on("popupopen", (event) => {
    // Never wider than the screen minus some margin (phones are ~390px wide, and rotate).
    event.popup.options.maxWidth = Math.min(300, window.innerWidth - 40);
    event.popup.update();
    const source = event.popup && event.popup._source;
    for (const [id, entry] of entries) if (entry.marker === source) openId = id;
  });
  map.on("popupclose", () => {
    if (!rebuilding) openId = null;
  });

  function setListings(listings) {
    rebuilding = true;
    map.closePopup(); // clearLayers alone can leave the old popup in the page
    cluster.clearLayers();
    entries.clear();
    const markers = [];
    for (const listing of listings) {
      if (listing.lat === null || listing.lon === null) continue;
      // pmIgnore: keep Leaflet-Geoman's editing tools away from the listing pins.
      const marker = L.marker([listing.lat, listing.lon], {
        icon: iconFor(listing),
        pmIgnore: true,
        keyboard: false,
      });
      // Functions (not elements) so cards are only built when actually hovered/opened.
      // Not on touch screens: Leaflet opens tooltips on tap, which would stack the hover card
      // on top of the popup that the same tap opens.
      if (!window.mapperDevice.touch) {
        marker.bindTooltip(() => buildCard(listing), {
          direction: "top",
          offset: [0, -10],
          opacity: 1,
          className: "card-tip",
        });
      }
      // Built once per marker: Leaflet calls this function again on every popup.update(), and
      // buildPopup starts a fetch, so without the cache the update after the fetch would loop.
      let popupContent = null;
      marker.bindPopup(() => popupContent || (popupContent = buildPopup(listing)), {
        maxWidth: 300, // narrowed to the screen on every open, see the popupopen handler
        className: "card-popup",
      });
      marker.on("click", () =>
        document.dispatchEvent(new CustomEvent("mapper:marker-click", { detail: { id: listing.id } }))
      );
      marker.on("mouseover", () =>
        document.dispatchEvent(new CustomEvent("mapper:marker-hover", { detail: { id: listing.id } }))
      );
      marker.on("mouseout", () =>
        document.dispatchEvent(new CustomEvent("mapper:marker-hover", { detail: { id: null } }))
      );
      entries.set(listing.id, { marker, listing });
      markers.push(marker);
    }
    cluster.addLayers(markers); // bulk add is much faster than one by one
    rebuilding = false;
    const reopen = openId === null ? null : entries.get(openId);
    if (reopen && cluster.getVisibleParent(reopen.marker) === reopen.marker) {
      reopen.marker.openPopup();
    } else {
      openId = null;
    }
  }

  // A toggle just succeeded: repaint that pin now (the refetch that follows is the truth).
  document.addEventListener("mapper:alerts-changed", (event) => {
    const entry = entries.get(event.detail.id);
    if (!entry) return;
    entry.listing.price_alerts_ignored = event.detail.ignored;
    entry.marker.setIcon(iconFor(entry.listing));
  });

  // Marker (or the cluster currently hiding it) gets a highlight class from a hovered list row.
  function highlight(id, on) {
    const entry = entries.get(id);
    if (!entry) return;
    const visible = cluster.getVisibleParent(entry.marker);
    const node = visible && visible.getElement && visible.getElement();
    if (node) node.classList.toggle("pin-hover", on);
  }

  // From a list row: zoom out of any cluster so the marker exists, then open its popup.
  function select(id) {
    const entry = entries.get(id);
    if (!entry) return;
    cluster.zoomToShowLayer(entry.marker, () => {
      map.panTo(entry.marker.getLatLng());
      entry.marker.openPopup();
    });
  }

  document.addEventListener("mapper:listings", (event) => setListings(event.detail.listings));

  return { highlight, select };
})();
