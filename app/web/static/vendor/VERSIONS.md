# Vendored frontend libraries

Downloaded once from jsDelivr (exact versions, npm package contents) and committed. Nothing is
loaded from a CDN at runtime. To upgrade: download the new version into a new folder, update
`index.html`, recompute the hashes, delete the old folder.

| Package | Version | Source | License |
|---|---|---|---|
| leaflet | 1.9.4 | https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/ | BSD-2-Clause (`leaflet-1.9.4/LICENSE`; header kept in `leaflet.js`) |
| @geoman-io/leaflet-geoman-free | 2.20.6 | https://cdn.jsdelivr.net/npm/@geoman-io/leaflet-geoman-free@2.20.6/dist/ | MIT (`leaflet-geoman-2.20.6/LICENSE`) |
| leaflet.markercluster | 1.5.3 | https://cdn.jsdelivr.net/npm/leaflet.markercluster@1.5.3/dist/ | MIT (`leaflet-markercluster-1.5.3/MIT-LICENCE.txt`) |

Notes: Geoman's minified bundle carries no license banner, hence the separate LICENSE file.
The bundled files end with a `sourceMappingURL` comment; the map files are not vendored (browsers
only request them when dev tools are open).

## SHA-256

| File | SHA-256 |
|---|---|
| `leaflet-1.9.4/images/layers.png` | 1dbbe9d028e292f36fcba8f8b3a28d5e8932754fc2215b9ac69e4cdecf5107c6 |
| `leaflet-1.9.4/images/layers-2x.png` | 066daca850d8ffbef007af00b06eac0015728dee279c51f3cb6c716df7c42edf |
| `leaflet-1.9.4/images/marker-icon.png` | 574c3a5cca85f4114085b6841596d62f00d7c892c7b03f28cbfa301deb1dc437 |
| `leaflet-1.9.4/images/marker-icon-2x.png` | 00179c4c1ee830d3a108412ae0d294f55776cfeb085c60129a39aa6fc4ae2528 |
| `leaflet-1.9.4/images/marker-shadow.png` | 264f5c640339f042dd729062cfc04c17f8ea0f29882b538e3848ed8f10edb4da |
| `leaflet-1.9.4/leaflet.css` | a7837102824184820dfa198d1ebcd109ff6d0ff9a2672a074b9a1b4d147d04c6 |
| `leaflet-1.9.4/leaflet.js` | db49d009c841f5ca34a888c96511ae936fd9f5533e90d8b2c4d57596f4e5641a |
| `leaflet-1.9.4/LICENSE` | 53e8dc25862014e4324741ca18fbe3611e11d42ef69f59f86ea8c5389647d4cb |
| `leaflet-geoman-2.20.6/leaflet-geoman.css` | a0df8e0f6301f9f71d772b2c61913bb9094ae0735fd2223ccd1aecd871ea250c |
| `leaflet-geoman-2.20.6/leaflet-geoman.min.js` | fd47ceb5381279f70aecdd1682168276c7b61fdd57b71c3b0729c21a86dc88f4 |
| `leaflet-geoman-2.20.6/LICENSE` | b8f81bc43788014a8be76982feb763d554b5b5218a1797fe4bedffd4df22e067 |
| `leaflet-markercluster-1.5.3/leaflet.markercluster.js` | 1e4e1d22972a3926f48598e0caf14e3fe7049835d428a344fed4f9e3665b3508 |
| `leaflet-markercluster-1.5.3/MarkerCluster.css` | 614dea0a98ff3f4ead74f04918f6b1d1b9ba435c25b5fc23b21a394d1e3e4d87 |
| `leaflet-markercluster-1.5.3/MarkerCluster.Default.css` | 61258232d98d64dc2a7b1e02130d67421bc5b9bda5994eef70228ff97570c170 |
| `leaflet-markercluster-1.5.3/MIT-LICENCE.txt` | 3133dacd38250bd1f524d8166cc60a016a382522e062fce143691c65bf5e4b3d |
