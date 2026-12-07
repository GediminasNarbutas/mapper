// The editable search-area polygon: load, draw, edit (Leaflet-Geoman), save, cancel, history,
// reset to the region's built-in default.
(function () {
  const map = window.mapperMap;
  const el = {
    edit: document.getElementById("btn-edit"),
    draw: document.getElementById("btn-draw"),
    save: document.getElementById("btn-save"),
    cancel: document.getElementById("btn-cancel"),
    revert: document.getElementById("btn-revert"),
    reset: document.getElementById("btn-area-reset"),
    history: document.getElementById("history"),
    help: document.getElementById("help"),
    removePoints: document.getElementById("btn-remove-points"),
    status: document.getElementById("status"),
  };
  const POLYGON_STYLE = { color: "#0a84ff", weight: 3, fillColor: "#0a84ff", fillOpacity: 0.12 };

  let polygon = null; // the single Leaflet polygon currently on the map
  let removing = false; // "Remove points" is on: a tap on a vertex deletes it

  // Every area request names the region on screen (the server also remembers it, but the URL
  // may have chosen another one).
  function regionQuery() {
    return "?region=" + encodeURIComponent(window.mapperRegion.current);
  }

  function say(message, kind) {
    // textContent (not innerHTML): messages can contain text that came from the server.
    el.status.textContent = message;
    el.status.className = kind || "";
  }

  // The server stores GeoJSON as [lon, lat]; Leaflet wants [lat, lon].
  function geometryToLatLngs(geometry) {
    const ring = geometry.coordinates[0];
    return ring.slice(0, -1).map((p) => [p[1], p[0]]); // drop the closing duplicate point
  }

  function polygonToGeometry() {
    // Single outer ring only (the server rejects holes). Close the ring explicitly.
    const points = polygon.getLatLngs()[0].map((ll) => [ll.lng, ll.lat]);
    points.push(points[0]);
    return { type: "Polygon", coordinates: [points] };
  }

  async function api(method, path, body) {
    const options = { method: method, credentials: "same-origin", headers: {} };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    // For PUT/POST the browser adds the Origin header by itself, which the server's
    // same-origin check relies on.
    const response = await fetch(path, options);
    let data = null;
    try {
      data = await response.json();
    } catch (e) {
      // non-JSON body: leave data as null
    }
    if (!response.ok) {
      const detail = data && data.detail;
      // Our own errors carry a string; FastAPI's generic validation errors carry a list.
      throw new Error(
        typeof detail === "string" ? detail : "Request failed (" + response.status + ")"
      );
    }
    return data;
  }

  // The map starts on a fixed spot (Kaunas); the first fit jumps to the selected region's area
  // instead of animating a long pan across the country, which also kept the map busy while the
  // user's first clicks were landing.
  let firstFit = true;

  function showPolygon(geometry, fit) {
    if (polygon) {
      polygon.pm.disable();
      map.removeLayer(polygon);
    }
    polygon = L.polygon(geometryToLatLngs(geometry), POLYGON_STYLE).addTo(map);
    if (fit) {
      map.fitBounds(polygon.getBounds().pad(0.1), { animate: !firstFit });
      firstFit = false;
    }
  }

  // Geoman options while editing. Desktop deletes a vertex with right-click ("contextmenu");
  // a touch screen has no right-click, so "Remove points" switches that to a plain click/tap.
  function editOptions() {
    return {
      // allowSelfIntersection: the server does not check it either; don't block the user mid-edit.
      allowSelfIntersection: true,
      snappable: false,
      removeVertexOn: removing ? "click" : "contextmenu",
      // A shape needs 3 points. Geoman would only flash the shape; say why nothing happened.
      removeVertexValidation: ({ layer }) => {
        if (layer.getLatLngs()[0].length <= 3) {
          say("A shape needs at least 3 points.", "error");
          return false;
        }
        return true;
      },
    };
  }

  function setRemoving(on) {
    // While "Draw new" is active there is no polygon to edit yet (the old one is switched off).
    if (map.pm.globalDrawModeEnabled()) return;
    removing = on;
    el.removePoints.setAttribute("aria-pressed", String(on));
    el.removePoints.textContent = on ? "Done removing" : "Remove points";
    // Two quick taps on corners are a "double tap", which would zoom the map in mid-removal.
    if (on) map.doubleClickZoom.disable();
    else map.doubleClickZoom.enable();
    // Geoman reads removeVertexOn when it creates the vertex handles: recreate them.
    polygon.pm.disable();
    polygon.pm.enable(editOptions());
    say(on ? "Tap a point to delete it." : "Editing. Save keeps your changes, Cancel discards them.");
  }

  function setEditing(on) {
    el.edit.hidden = on;
    el.draw.hidden = !on;
    el.save.hidden = !on;
    el.cancel.hidden = !on;
    el.help.hidden = !on;
    el.removePoints.hidden = !on;
    removing = false;
    map.doubleClickZoom.enable();
    el.removePoints.setAttribute("aria-pressed", "false");
    el.removePoints.textContent = "Remove points";
    el.revert.disabled = on;
    el.reset.disabled = on;
    el.history.disabled = on;
    document.dispatchEvent(new CustomEvent("mapper:editing", { detail: { on: on } }));
    if (on && window.mapperDevice.compact()) {
      // The phone layout just swapped the tab bar for editing buttons, so the map changed size:
      // fit the whole shape into what is left, or part of it may sit off screen.
      map.invalidateSize();
      map.fitBounds(polygon.getBounds().pad(0.1), { animate: false });
    }
    map.pm.disableDraw();
    if (on) {
      polygon.pm.enable(editOptions());
    } else {
      polygon.pm.disable();
    }
  }

  async function loadHistory() {
    const items = await api("GET", "/api/area/history" + regionQuery());
    el.history.replaceChildren();
    for (const item of items) {
      const option = document.createElement("option");
      option.value = String(item.id);
      option.textContent =
        "#" + item.id + "  " + item.created_at + "  (" + item.vertex_count + " points)" +
        (item.is_default ? "  - current" : "");
      option.selected = item.is_default;
      el.history.appendChild(option);
    }
  }

  // The server recomputes which listings are inside the area whenever it changes, so the
  // listings must be fetched again (filters.js listens for this).
  function listingsChanged() {
    document.dispatchEvent(new Event("mapper:refresh"));
  }

  async function refresh(fit) {
    const area = await api("GET", "/api/area" + regionQuery());
    showPolygon(area.geojson, fit);
    await loadHistory();
  }

  el.edit.addEventListener("click", () => {
    setEditing(true);
    say("Editing. Save keeps your changes, Cancel discards them.");
  });

  el.removePoints.addEventListener("click", () => setRemoving(!removing));

  el.draw.addEventListener("click", () => {
    // The old polygon stays on the map until the new one is finished, so Cancel is still safe.
    polygon.pm.disable();
    map.pm.enableDraw("Polygon", { allowSelfIntersection: true, snappable: false });
    say("Click points on the map; click the first point again to close the shape.");
  });

  map.on("pm:create", (event) => {
    if (event.shape !== "Polygon") return;
    // Keep exactly one polygon: the freshly drawn one replaces the old one. Closing the
    // ring joins all clicked points into a single plot.
    map.removeLayer(polygon);
    polygon = event.layer;
    polygon.setStyle(POLYGON_STYLE);
    setEditing(true);
    say("New area drawn. Save to keep it.");
  });

  el.save.addEventListener("click", async () => {
    try {
      const saved = await api("PUT", "/api/area" + regionQuery(), polygonToGeometry());
      showPolygon(saved.geojson, false);
      setEditing(false);
      await loadHistory();
      listingsChanged();
      say("Saved as version #" + saved.id + ".", "ok");
    } catch (e) {
      // Stay in edit mode so the user can fix the shape.
      say(e.message, "error");
    }
  });

  el.cancel.addEventListener("click", async () => {
    try {
      const area = await api("GET", "/api/area" + regionQuery());
      showPolygon(area.geojson, false);
      setEditing(false);
      say("Changes discarded.");
    } catch (e) {
      say(e.message, "error");
    }
  });

  el.revert.addEventListener("click", async () => {
    const id = el.history.value;
    if (!id) return;
    try {
      const saved = await api(
        "POST",
        "/api/area/revert/" + encodeURIComponent(id) + regionQuery()
      );
      showPolygon(saved.geojson, true);
      await loadHistory();
      listingsChanged();
      say("Version #" + id + " restored and saved as #" + saved.id + ".", "ok");
    } catch (e) {
      say(e.message, "error");
    }
  });

  // The built-in polygon of a region can change between releases (Kaunas and Vilnius now include
  // their district); this saves it as a new version. Nothing is lost: History keeps the old one.
  el.reset.addEventListener("click", async () => {
    try {
      const saved = await api("POST", "/api/area/reset" + regionQuery());
      showPolygon(saved.geojson, true);
      await loadHistory();
      listingsChanged();
      say("Area reset to the default, saved as #" + saved.id + ". Earlier versions are in History.", "ok");
    } catch (e) {
      say(e.message, "error");
    }
  });

  // Another region was picked: show its area, fly the map there and load its history.
  document.addEventListener("mapper:region-changed", async (event) => {
    try {
      showPolygon(event.detail.area.geojson, false);
      map.flyToBounds(polygon.getBounds().pad(0.1));
      say("");
      await loadHistory();
    } catch (e) {
      say(e.message, "error");
    }
  });

  window.mapperRegion.ready.then(() => refresh(true)).catch((e) => say(e.message, "error"));
})();
