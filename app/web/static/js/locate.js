// "Fix location": move one listing's pin by typing an address (Find) or by dragging it, then
// Save. The server applies it to the whole duplicate group and keeps it across scrapes; "Reset to
// scraped" gives the scraped position back. Only the bar (#locate-bar) and one draggable marker
// live here; map.js starts it from the popup (`window.mapperLocate.start(listing)`).
// Texts that come from the server only ever go into the page with textContent.
window.mapperLocate = (function () {
  const map = window.mapperMap;
  const dom = {
    bar: document.getElementById("locate-bar"),
    address: document.getElementById("locate-address"),
    find: document.getElementById("locate-find"),
    save: document.getElementById("locate-save"),
    cancel: document.getElementById("locate-cancel"),
    reset: document.getElementById("locate-reset"),
    undo: document.getElementById("locate-undo"),
    message: document.getElementById("locate-message"),
    editArea: document.getElementById("btn-edit"),
  };
  const KNOWN_TYPES = ["apartment", "house", "land"]; // only these become CSS class names

  let session = null; // { listing, marker, address } while the bar is open
  let areaEditing = false;

  async function request(method, url, body) {
    const options = { method: method, credentials: "same-origin", headers: {} };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    let data = null;
    try {
      data = await response.json();
    } catch (e) {
      // non-JSON body: leave data as null
    }
    if (!response.ok) {
      const detail = data && data.detail;
      // Our own errors carry a string; FastAPI's validation errors carry a list.
      throw new Error(
        typeof detail === "string" ? detail : "Request failed (" + response.status + ")"
      );
    }
    return data;
  }

  function say(text) {
    dom.message.textContent = text;
  }

  // Which buttons show: "edit" = normal editing, "saved-outside" = saved, but out of the area.
  function showMode(mode) {
    const editing = mode === "edit";
    dom.address.hidden = !editing;
    dom.find.hidden = !editing;
    dom.save.hidden = !editing;
    dom.reset.hidden = !(editing && session && session.listing.location_manual);
    dom.undo.hidden = editing;
    dom.cancel.textContent = editing ? "Cancel" : "Close";
  }

  function close() {
    if (session) map.removeLayer(session.marker);
    session = null;
    dom.bar.hidden = true;
    dom.editArea.disabled = false;
    say("");
  }

  function pinIcon(listing) {
    const classes = ["pin", "pin-manual", "locate-pin"];
    if (KNOWN_TYPES.includes(listing.type)) classes.push("pin-" + listing.type);
    // Same bigger touch box as the listing pins (see map.js iconFor).
    if (window.mapperDevice.touch) classes.push("pin-touch");
    const box = window.mapperDevice.touch ? 36 : 22;
    return L.divIcon({
      className: classes.join(" "),
      html: "",
      iconSize: [box, box],
      iconAnchor: [box / 2, box / 2],
    });
  }

  // Called from the popup button. Throws an Error with a message for the popup to show.
  function start(listing) {
    if (areaEditing) throw new Error("Finish editing the search area first.");
    close();
    map.closePopup();
    const marker = L.marker([listing.lat, listing.lon], {
      icon: pinIcon(listing),
      draggable: true,
      pmIgnore: true, // keep Leaflet-Geoman's editing tools away from this pin
      keyboard: false,
      zIndexOffset: 1000,
    }).addTo(map);
    session = { listing: listing, marker: marker, address: null };
    // A drag after Find makes the typed address untrue, so it is not stored with the point.
    marker.on("dragend", () => {
      session.address = null;
      say("Pin moved. Save to keep this position.");
    });
    dom.address.value = "";
    dom.editArea.disabled = true; // one editor at a time
    dom.bar.hidden = false;
    // The popup's auto-pan and the bar (which makes the map shorter) can leave the pin at the
    // edge of the map, under a finger-sized tab bar. On a phone, put it back in the middle.
    if (window.mapperDevice.compact()) {
      map.invalidateSize();
      map.setView(marker.getLatLng(), map.getZoom(), { animate: false });
    }
    showMode("edit");
    say("Type an address and press Find, or drag the pin.");
  }

  async function find() {
    const text = dom.address.value.trim();
    if (!session || text.length < 3) {
      say("Type at least 3 characters of the address.");
      return;
    }
    dom.find.disabled = true;
    try {
      const found = await request("POST", "/api/geocode", {
        address: text,
        region: window.mapperRegion.current,
      });
      if (!session) return; // closed while waiting
      session.marker.setLatLng([found.lat, found.lon]);
      session.address = text;
      map.setView([found.lat, found.lon], Math.max(map.getZoom(), 16));
      say(
        found.in_area
          ? "Found. Drag the pin to fine-tune, then Save."
          : "Found, but outside the search area: the listing would be hidden if you save here."
      );
    } catch (e) {
      say(e.message);
    } finally {
      dom.find.disabled = false;
    }
  }

  async function save() {
    if (!session) return;
    const at = session.marker.getLatLng();
    dom.save.disabled = true;
    try {
      const saved = await request("PUT", "/api/listings/" + encodeURIComponent(session.listing.id) + "/location", {
        lat: at.lat,
        lon: at.lng,
        address: session.address,
      });
      document.dispatchEvent(new Event("mapper:refresh"));
      if (saved.in_area) {
        close();
        return;
      }
      // Saved outside the search area: the listing leaves the map and list. Offer the way back.
      map.removeLayer(session.marker);
      showMode("saved-outside");
      say("Saved, but this point is outside the search area, so the listing is hidden now.");
    } catch (e) {
      say("Could not save: " + e.message);
    } finally {
      dom.save.disabled = false;
    }
  }

  async function afterChange() {
    document.dispatchEvent(new Event("mapper:refresh"));
    close();
  }

  // "Reset to scraped": back to the position the scraper found.
  async function resetToScraped() {
    if (!session) return;
    dom.reset.disabled = true;
    try {
      await request("DELETE", "/api/listings/" + encodeURIComponent(session.listing.id) + "/location");
      afterChange();
    } catch (e) {
      say("Could not reset: " + e.message);
    } finally {
      dom.reset.disabled = false;
    }
  }

  // "Undo" after a save outside the area: back to how it was BEFORE this session. A listing that
  // was already hand-placed returns to that earlier point; any other returns to the scraped one.
  async function undo() {
    if (!session) return;
    const before = session.listing;
    const url = "/api/listings/" + encodeURIComponent(before.id) + "/location";
    dom.undo.disabled = true;
    try {
      if (before.location_manual) {
        await request("PUT", url, {
          lat: before.lat,
          lon: before.lon,
          address: before.manual_address || null,
        });
      } else {
        await request("DELETE", url);
      }
      afterChange();
    } catch (e) {
      say("Could not undo: " + e.message);
    } finally {
      dom.undo.disabled = false;
    }
  }

  dom.find.addEventListener("click", find);
  dom.address.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      find();
    }
  });
  dom.save.addEventListener("click", save);
  dom.cancel.addEventListener("click", close);
  dom.reset.addEventListener("click", resetToScraped);
  dom.undo.addEventListener("click", undo);
  document.addEventListener("mapper:region-changed", close);
  document.addEventListener("mapper:editing", (event) => {
    areaEditing = event.detail.on;
  });

  // The pin's [lat, lon] while the bar is open, else null (used by the browser tests).
  function position() {
    if (!session) return null;
    const at = session.marker.getLatLng();
    return [at.lat, at.lng];
  }

  return { start, position };
})();
