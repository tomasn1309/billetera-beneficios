/* Adaptador Leaflet + OpenStreetMap (gratis, sin API key). Es el mapa por defecto de la web.
   Si Leaflet no cargó, queda el mapa SVG; si config.js trae googleMapsKey, map-google.js lo reemplaza. */
(function () {
  if (!window.L) return;
  const svgFactory = window.BB_createMap;
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const isDark = () => {
    const t = document.documentElement.dataset.theme;
    return t === "dark" || (t !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  };
  const TILES = {
    light: "https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png",
    dark: "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png"
  };
  const ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions">CARTO</a>';

  window.BB_createMap = async function (el, opts) {
    let map;
    try {
      el.innerHTML = "";
      map = L.map(el, { zoomControl: true, attributionControl: true }).setView([-33.445, -70.62], 12);
    } catch (err) {
      return svgFactory(el, opts);
    }
    let tiles = L.tileLayer(isDark() ? TILES.dark : TILES.light, { attribution: ATTR, subdomains: "abcd", maxZoom: 19 }).addTo(map);
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => tiles.setUrl(isDark() ? TILES.dark : TILES.light));

    const useCluster = !!L.markerClusterGroup;
    const layer = (useCluster ? L.markerClusterGroup({
      showCoverageOnHover: false, maxClusterRadius: 42, spiderfyOnMaxZoom: true, chunkedLoading: true, disableClusteringAtZoom: 17,
      iconCreateFunction: c => {
        const n = c.getChildCount(), size = n < 10 ? 34 : n < 100 ? 40 : 46;
        return L.divIcon({ html: `<div class="bb-cluster" style="width:${size}px;height:${size}px">${n}</div>`, className: "", iconSize: [size, size] });
      }
    }) : L.layerGroup()).addTo(map);
    let userLayer = null, picking = false;
    map.on("click", e => {
      if (!picking) return;
      picking = false; el.style.cursor = "";
      opts.onPick({ lat: e.latlng.lat, lng: e.latlng.lng });
    });

    return {
      render(spots, key) {
        layer.clearLayers();
        let act = null;
        const ms = [];
        for (const sp of spots) {
          const on = sp.key === key;
          const n = sp.items.length;
          const m = L.marker([sp.lat, sp.lng], {
            icon: L.divIcon({
              className: "", iconSize: sp.mall ? [28, 28] : [20, 20],
              html: sp.mall ? `<div class="bb-mall${on ? " act" : ""}">${n}</div>`
                : `<div class="bb-pin${on ? " act" : ""}" style="--c:${css("--" + sp.colorVar)}">${n > 1 ? n : ""}</div>`
            }),
            zIndexOffset: on ? 1000 : sp.mall ? 100 : 0, title: sp.label
          });
          m.on("click", () => opts.onSpot(sp.key));
          if (on) { m.bindPopup(window.BB_spotInfoHTML(sp), { maxWidth: 280 }); act = m; }
          ms.push(m);
        }
        layer.addLayers ? layer.addLayers(ms) : ms.forEach(m => m.addTo(layer));
        if (act) {
          if (layer.zoomToShowLayer) layer.zoomToShowLayer(act, () => act.openPopup());
          else act.openPopup();
        }
      },
      setUser(u) {
        if (userLayer) { userLayer.remove(); userLayer = null; }
        if (!u) return;
        const c = css("--user");
        userLayer = L.layerGroup([
          L.circle([u.lat, u.lng], { radius: 1000, color: c, weight: 1, opacity: .4, fillColor: c, fillOpacity: .07, interactive: false }),
          L.circleMarker([u.lat, u.lng], { radius: 8, color: "#ffffff", weight: 3, fillColor: c, fillOpacity: 1 }).bindTooltip("Tú")
        ]).addTo(map);
      },
      focus(lat, lng, z) { map.setView([lat, lng], z || 14); },
      fit() { map.setView([-33.445, -70.62], 12); },
      startPick() { picking = true; el.style.cursor = "crosshair"; },
      resize() { setTimeout(() => map.invalidateSize(), 50); }
    };
  };
})();
