// Small helpers shared by the other scripts. Everything that shows scraped text goes through
// `el(..., text)`, which uses textContent: the browser can never treat that text as HTML.
window.mapperFormat = (function () {
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  // 123000 -> "€ 123 000"
  function price(value) {
    if (value === null || value === undefined) return "price n/a";
    return "€ " + String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  }

  // Living area in m2 and plot in ares (1 are = 100 m2), whichever the listing has.
  function size(listing) {
    const parts = [];
    if (listing.area_m2 !== null) parts.push(Math.round(listing.area_m2 * 10) / 10 + " m²");
    if (listing.plot_ares !== null) parts.push(Math.round(listing.plot_ares * 10) / 10 + " ares");
    return parts.join(" · ");
  }

  // Price per m2 of living area; for land (no living area) per m2 of plot.
  function pricePerM2(listing) {
    if (listing.price === null) return null;
    let m2 = listing.area_m2;
    if (!m2 && listing.plot_ares) m2 = listing.plot_ares * 100;
    return m2 ? listing.price / m2 : null;
  }

  function date(iso) {
    if (!iso) return "";
    const parsed = new Date(iso);
    return isNaN(parsed.getTime()) ? "" : parsed.toLocaleDateString();
  }

  function dateTime(iso) {
    if (!iso) return "";
    const parsed = new Date(iso);
    return isNaN(parsed.getTime()) ? "" : parsed.toLocaleString();
  }

  // Server-built values, double-checked here so a bug there cannot become a bad link.
  function isHttps(url) {
    return typeof url === "string" && url.startsWith("https://");
  }

  function isThumbUrl(url) {
    return typeof url === "string" && url.startsWith("/thumbs/");
  }

  return { el, price, size, pricePerM2, date, dateTime, isHttps, isThumbUrl };
})();
