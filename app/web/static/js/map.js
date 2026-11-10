// Creates the one shared Leaflet map. Other scripts use `window.mapperMap`.

// Leaflet normally guesses where its marker images live from the CSS file URL; being
// explicit avoids broken marker icons if that guess ever fails.
L.Icon.Default.imagePath = "/static/vendor/leaflet-1.9.4/images/";

// Rough middle of the Palanga coast; area.js re-centers on the polygon once it is loaded.
window.mapperMap = L.map("map").setView([55.95, 21.07], 11);

// OSM tile usage policy requires visible attribution. Tiles are fetched by the browser
// directly from OSM (allowed by the CSP img-src).
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution:
    '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
}).addTo(window.mapperMap);
