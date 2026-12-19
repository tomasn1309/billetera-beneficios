/* Mi Billetera de Beneficios: lógica compartida por la web (Google Maps / Leaflet) y la versión artifact (mapa SVG). */
(function () {
  "use strict";
  const DAYS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"];
  const FULL = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"];
  const FULLCAP = FULL.map(d => d[0].toUpperCase() + d.slice(1));
  const PREFERRED = ["bch", "fal", "itau", "cop", "ent"];
  const MODOS = { presencial: "En el local", delivery: "Delivery", online: "En el sitio web", app: "Con la app" };
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const store = {
    get(k, d) { try { const v = localStorage.getItem("bb-" + k); return v == null ? d : JSON.parse(v); } catch (_) { return d; } },
    set(k, v) { try { localStorage.setItem("bb-" + k, JSON.stringify(v)); } catch (_) {} }
  };

  const now = new Date();
  const todayIdx = (now.getDay() + 6) % 7;
  const todayISO = now.toISOString().slice(0, 10);

  let DATA, SUC, COMUNAS, MAP, ORDER = [];
  const LOCS = new Map();     // id de beneficio -> todas sus ubicaciones (direcciones del banco + sucursales)
  const st = {
    day: todayIdx,
    provs: null,
    cat: "",
    q: "",
    modes: new Set(store.get("modes", [])),
    cards: store.get("cards", {}),         // { proveedor: [ids de mis tarjetas] }
    otras: store.get("otras", false),      // mostrar también lo que no aplica a mis tarjetas
    view: store.get("lista", "banco"),     // banco | lugar
    user: null,
    near: false,
    active: null,
    spot: null
  };

  /* ---------- utilidades ---------- */
  function km(a, b) {
    const R = 6371, r = Math.PI / 180;
    const dLat = (b.lat - a.lat) * r, dLng = (b.lng - a.lng) * r;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }
  const fmtKm = d => d < 1 ? Math.round(d * 1000 / 10) * 10 + " m" : d.toFixed(d < 10 ? 1 : 0).replace(".", ",") + " km";
  const color = p => `var(--${DATA.proveedores[p]?.color || "ink"})`;
  const pname = p => DATA.proveedores[p]?.nombre || p;
  const mainOf = b => { const t = b.descuento.split(" "); const i = Math.max(0, t.findIndex(x => /\d/.test(x))); return t[i]; };
  const isNew = b => b.origen === "scraper" && b.primer_visto && (Date.parse(DATA.generado) - Date.parse(b.primer_visto)) / 864e5 <= 10;
  const mapsSearch = q => "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(q);
  const mapsDir = u => "https://www.google.com/maps/dir/?api=1&destination=" + u.lat + "," + u.lng +
    (st.user ? "&origin=" + st.user.lat + "," + st.user.lng : "");

  /* ubicaciones de un beneficio: las que da el banco + todas las sucursales de la cadena en la RM */
  function buildLocs() {
    for (const b of DATA.beneficios) {
      const out = [...(b.ubicaciones || [])];
      for (const u of (SUC.comercios?.[b.sucursales_key] || [])) {
        if (!out.some(o => Math.abs(o.lat - u.lat) < 0.0004 && Math.abs(o.lng - u.lng) < 0.0004)) out.push(u);
      }
      LOCS.set(b.id, out);
    }
  }
  const locsOf = b => LOCS.get(b.id) || [];
  const mallOf = u => (u.centro && SUC.centros?.[u.centro]) || null;
  const nearest = b => {
    if (!st.user) return null;
    let best = null;
    for (const u of locsOf(b)) { const d = km(st.user, u); if (!best || d < best.d) best = { d, u }; }
    return best;
  };

  /* ---------- qué tarjeta tengo ---------- */
  function cardInfo(b) {
    const need = b.tarjetas_ids || [];
    const mine = st.cards[b.proveedor] || [];
    if (!need.length) return { ok: true, tag: "" };
    if (!mine.length) return { ok: true, tag: "need" };
    return need.some(id => mine.includes(id)) ? { ok: true, tag: "mine" } : { ok: false, tag: "other" };
  }
  function cardNames(b) {
    const cat = DATA.proveedores[b.proveedor]?.tarjetas || [];
    return (b.tarjetas_ids || []).map(id => cat.find(c => c.id === id)?.nombre).filter(Boolean);
  }
  const myCardCount = () => Object.values(st.cards).reduce((n, a) => n + a.length, 0);

  /* ---------- filtros ---------- */
  function active() {
    return DATA.beneficios.filter(b => b.estado === "activo" && (!b.vigencia_hasta || b.vigencia_hasta >= todayISO));
  }
  function base() {   // todo menos el día
    const q = st.q.trim().toLowerCase();
    return active().filter(b => st.provs.has(b.proveedor) && (!st.cat || b.categoria === st.cat) &&
      (!st.modes.size || (b.modo || []).some(m => st.modes.has(m))) &&
      (!q || (b.comercio + " " + b.detalle).toLowerCase().includes(q)));
  }
  function visible() {
    return base().filter(b => b.dias.includes(st.day) && (st.otras || cardInfo(b).ok));
  }
  const hiddenByCard = () => base().filter(b => b.dias.includes(st.day) && !cardInfo(b).ok).length;

  /* ---------- render ---------- */
  function renderHead() {
    const vis = visible();
    const best = vis.filter(b => b.descuento_valor).sort((a, b) => b.descuento_valor - a.descuento_valor)[0];
    $("#dayTitle").textContent = st.day === todayIdx ? "Hoy, " + FULL[st.day] : FULLCAP[st.day];
    $("#lede").innerHTML = vis.length
      ? `<b>${vis.length} beneficios</b> ${myCardCount() ? "con tus tarjetas" : "de tus bancos"}${best ? `; el mayor es <b>${esc(best.descuento)} en ${esc(best.comercio)}</b>` : ""}.`
      : "Ningún beneficio con estos filtros.";
    $("#cardsCount").textContent = myCardCount() ? String(myCardCount()) : "";
  }

  function renderWeek() {
    const b0 = base().filter(b => st.otras || cardInfo(b).ok);
    const counts = DAYS.map((_, i) => ORDER.map(p => b0.filter(b => b.proveedor === p && b.dias.includes(i)).length));
    const max = Math.max(1, ...counts.map(c => c.reduce((a, b) => a + b, 0)));
    $("#week").innerHTML = DAYS.map((d, i) => {
      const tot = counts[i].reduce((a, b) => a + b, 0);
      const bars = ORDER.map((p, j) => counts[i][j] ? `<i style="--c:${color(p)};height:${counts[i][j] / max * 100}%"></i>` : "").join("");
      return `<button type="button" class="wd" data-d="${i}" aria-pressed="${i === st.day}" aria-label="${FULLCAP[i]}: ${tot} beneficios">
        <span class="name">${d}</span><span class="bars" aria-hidden="true">${bars}</span>
        <span class="n">${tot}</span><span class="today-mark">${i === todayIdx ? "hoy" : ""}</span></button>`;
    }).join("");
  }

  function renderFilters() {
    $("#provChips").innerHTML = ORDER.map(p => `<button type="button" class="chip" data-p="${p}" style="--c:${color(p)}" aria-pressed="${st.provs.has(p)}"><i></i>${esc(pname(p))}</button>`).join("");
    $("#modeChips").innerHTML = Object.entries(MODOS).map(([k, v]) => `<button type="button" class="chip mode" data-m="${k}" aria-pressed="${st.modes.has(k)}">${esc(v)}</button>`).join("");
    const sel = $("#cat");
    if (!sel.options.length) {
      sel.innerHTML = `<option value="">Comida y tiendas</option>` + Object.entries(DATA.categorias).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
    }
    $("#viewTabs").innerHTML = [["banco", "Por banco"], ["lugar", "Por lugar"]].map(([k, v]) => `<button type="button" data-v="${k}" aria-pressed="${st.view === k}">${v}</button>`).join("");
  }

  function modePills(b) {
    return (b.modo || []).map(m => `<span class="pill m-${m}">${esc(MODOS[m] || m)}</span>`).join("");
  }

  function itemHTML(b) {
    const n = nearest(b);
    const locs = locsOf(b);
    const soloOnline = (b.modo || []).length > 0 && b.modo.every(m => m !== "presencial");
    const toks = b.descuento.split(" "), mi = Math.max(0, toks.findIndex(t => /\d/.test(t)));
    const main = toks[mi], rest = toks.filter((_, i) => i !== mi).join(" ");
    const ci = cardInfo(b);
    const facts = [];
    if (ci.tag === "mine") facts.push(`<li class="ok">✓ Con tu tarjeta</li>`);
    else if (ci.tag === "need") facts.push(`<li><span>Con</span> ${esc(cardNames(b).join(", ") || b.tarjetas)}</li>`);
    else if (ci.tag === "other") facts.push(`<li class="warn">Requiere ${esc(cardNames(b).join(", ") || b.tarjetas)}</li>`);
    else if (b.tarjetas) facts.push(`<li><span>Con</span> ${esc(b.tarjetas)}</li>`);
    if (b.tope) facts.push(`<li><span>Tope</span> ${esc(b.tope)}</li>`);
    if (b.dias.length === 7) facts.push(`<li>Todos los días</li>`);
    const malls = new Set(locs.map(u => u.centro).filter(Boolean));
    if (locs.length > 1) facts.push(`<li><b>${locs.length}</b> locales en la RM${malls.size ? `, ${malls.size} en centros comerciales` : ""}</li>`);
    if (b.verificado) facts.push(`<li><span>Vigente${b.vigencia_hasta ? " hasta" : ""}</span> ${b.vigencia_hasta ? new Date(b.vigencia_hasta + "T12:00").toLocaleDateString("es-CL", { day: "numeric", month: "short" }) : ""}</li>`);
    else facts.push(`<li class="warn">Confirma en la app antes de pagar</li>`);
    const links = [];
    if (n) links.push(`<a href="${mapsDir(n.u)}" target="_blank" rel="noopener">Cómo llegar${mallOf(n.u) ? " a " + esc(mallOf(n.u).nombre) : ""}</a>`);
    else if (b.cadena && !soloOnline) links.push(`<a href="${mapsSearch(b.comercio.replace(/\(.*\)/, "") + (st.user ? " cerca de " + st.user.lat + "," + st.user.lng : " Santiago"))}" target="_blank" rel="noopener">Buscar locales</a>`);
    links.push(`<a href="${esc(b.fuente)}" target="_blank" rel="noopener">Condiciones</a>`);
    return `<article class="item${st.active === b.id ? " active" : ""}" data-id="${esc(b.id)}" style="--c:${color(b.proveedor)}">
      <div class="disc${/\d/.test(main) ? "" : " word"}">${esc(main)}${rest ? `<small>${esc(rest)}</small>` : ""}</div>
      <div><h4>${esc(b.comercio)}${n ? `<span class="dist">a ${fmtKm(n.d)}</span>` : ""}${isNew(b) ? `<span class="new">Nuevo</span>` : ""}</h4>
      ${b.como_usar ? `<p class="how">${esc(b.como_usar)}</p>` : ""}
      ${b.detalle ? `<p>${esc(b.detalle)}</p>` : ""}
      <div class="pills">${modePills(b)}</div>
      <ul class="facts">${facts.join("")}</ul><div class="links">${links.join("")}</div></div></article>`;
  }

  function rowHTML(b, mall) {
    return `<div class="row2" data-id="${esc(b.id)}" data-mall="${esc(mall || "")}" style="--c:${color(b.proveedor)}">
      <b>${esc(mainOf(b))}</b><span><strong>${esc(b.comercio)}</strong> <em>${esc(pname(b.proveedor))}</em>${b.como_usar ? `<small>${esc(b.como_usar)}</small>` : ""}</span></div>`;
  }

  function renderList() {
    const vis = visible();
    const hid = hiddenByCard();
    $("#listCount").textContent = vis.length ? (st.near && st.user ? "Más cercanos primero" : "") : "";
    const hidNote = hid && !st.otras ? `<div class="hidnote">${hid} beneficio${hid === 1 ? "" : "s"} no aplica${hid === 1 ? "" : "n"} a tus tarjetas. <button type="button" id="showOther">Verlos</button></div>` : "";
    if (!vis.length) {
      $("#list").innerHTML = `<div class="empty"><strong>Sin beneficios para este filtro</strong>Prueba otro día, activa más bancos o quita el filtro de uso.</div>` + hidNote;
      return;
    }
    if (st.view === "lugar") return renderByPlace(vis, hidNote);
    if (st.near && st.user) {
      const sorted = vis.map(b => ({ b, n: nearest(b) })).sort((x, y) => (x.n ? x.n.d : 1e9) - (y.n ? y.n.d : 1e9));
      const withLoc = sorted.filter(x => x.n), rest = sorted.filter(x => !x.n);
      $("#list").innerHTML = hidNote +
        (withLoc.length ? `<div class="group"><h3>Con local cerca de ti <span>${withLoc.length}</span></h3>${withLoc.map(x => itemHTML(x.b)).join("")}</div>` : "") +
        (rest.length ? `<div class="group"><h3>Online y sin local ubicado <span>${rest.length}</span></h3>${rest.map(x => itemHTML(x.b)).join("")}</div>` : "");
      return;
    }
    $("#list").innerHTML = hidNote + ORDER.filter(p => vis.some(b => b.proveedor === p)).map(p => {
      const arr = vis.filter(b => b.proveedor === p).sort((a, b) => (a.dias.length === 7) - (b.dias.length === 7) || (b.descuento_valor || 0) - (a.descuento_valor || 0));
      return `<div class="group" style="--c:${color(p)}"><h3><i></i>${esc(pname(p))} <span>${arr.length}</span></h3>${arr.map(itemHTML).join("")}</div>`;
    }).join("");
  }

  /* vista "Por lugar": los centros comerciales que reúnen varios beneficios del día */
  function renderByPlace(vis, hidNote) {
    const malls = {};
    const sueltos = [], online = [];
    for (const b of vis) {
      const here = new Set(locsOf(b).map(u => u.centro).filter(Boolean));
      for (const c of here) (malls[c] = malls[c] || []).push(b);
      if (!here.size) (locsOf(b).length ? sueltos : online).push(b);
    }
    let keys = Object.keys(malls).filter(c => SUC.centros?.[c]);
    const dist = c => st.user ? km(st.user, SUC.centros[c]) : 0;
    keys.sort((a, b) => st.near && st.user ? dist(a) - dist(b) : malls[b].length - malls[a].length);
    const block = (title, arr, extra, mall) => `<div class="group place"><h3>${esc(title)} <span>${arr.length}</span>${extra || ""}</h3>${arr.map(b => rowHTML(b, mall)).join("")}</div>`;
    $("#list").innerHTML = hidNote +
      (keys.length ? keys.map(c => block(SUC.centros[c].nombre, malls[c], st.user ? `<em class="dist">a ${fmtKm(dist(c))}</em>` : "", c)).join("")
        : `<div class="empty"><strong>Aún no hay centros comerciales ubicados</strong>Se llenan solos cuando corre la actualización semanal.</div>`) +
      (sueltos.length ? block("Locales en la calle", sueltos, "", "") : "") +
      (online.length ? block("Online y sin local ubicado", online, "", "") : "");
  }

  /* ---------- mapa ---------- */
  function spots() {
    const by = {};
    for (const b of visible()) for (const u of locsOf(b)) {
      const mall = mallOf(u);
      const key = mall ? "c:" + u.centro : u.lat.toFixed(4) + "," + u.lng.toFixed(4);
      const s = by[key] = by[key] || (mall
        ? { key, lat: mall.lat, lng: mall.lng, label: mall.nombre, address: mall.nombre, mall: true, items: [] }
        : { key, lat: u.lat, lng: u.lng, label: u.nombre, address: u.direccion, aprox: u.aprox, items: [] });
      if (!s.items.includes(b)) s.items.push(b);
    }
    return Object.values(by).map(s => {
      const cv = s.mall ? "mall" : DATA.proveedores[s.items[0].proveedor]?.color || "ink";
      return { ...s, colorVar: cv, color: `var(--${cv})` };
    });
  }

  function renderMap() {
    if (!MAP) return;
    const sp = spots();
    MAP.render(sp, st.spot);
    const malls = sp.filter(s => s.mall).length;
    $("#mapCount").textContent = sp.length ? `${sp.length - malls} locales${malls ? ` y ${malls} centros comerciales` : ""} el ${FULL[st.day]}` : `Sin locales en el mapa el ${FULL[st.day]}`;
    renderSpotCard(sp.find(s => s.key === st.spot));
  }

  function spotRows(s) {
    return s.items.slice(0, 14).map(b => `<div class="row" style="--c:${color(b.proveedor)}"><b>${esc(mainOf(b))}</b><span>${esc(b.comercio)}, ${esc(pname(b.proveedor))}${b.como_usar ? `<small>${esc(b.como_usar)}</small>` : ""}</span></div>`).join("") +
      (s.items.length > 14 ? `<div class="row"><span>y ${s.items.length - 14} más…</span></div>` : "");
  }
  function renderSpotCard(s) {
    const el = $("#mapcard");
    if (!el) return;
    if (!s) { el.hidden = true; return; }
    const d = st.user ? `, a ${fmtKm(km(st.user, s))}` : "";
    el.innerHTML = `<h5>${s.mall ? "Centro comercial " : ""}${esc(s.address || s.label)}${d}</h5>${spotRows(s)}<div class="links"><a href="${mapsDir(s)}" target="_blank" rel="noopener">Cómo llegar</a></div>`;
    el.hidden = false;
  }
  window.BB_spotInfoHTML = s => `<div class="gm-iw"><h5>${s.mall ? "Centro comercial " : ""}${esc(s.address || s.label)}${st.user ? `, a ${fmtKm(km(st.user, s))}` : ""}</h5>${s.items.slice(0, 8).map(b => `<div class="row"><b style="color:${getComputedStyle(document.documentElement).getPropertyValue("--" + (DATA.proveedores[b.proveedor]?.color || "ink"))}">${esc(mainOf(b))}</b><span>${esc(b.comercio)}</span></div>`).join("")}${s.items.length > 8 ? `<div class="row"><span>y ${s.items.length - 8} más…</span></div>` : ""}<p><a href="${mapsDir(s)}" target="_blank" rel="noopener">Cómo llegar</a></p></div>`;

  function renderWhere() {
    $("#whereStatus").textContent = st.user ? `Usando ${st.user.label}` : "";
    $("#nearToggle").disabled = !st.user;
    $("#nearToggle").checked = st.near && !!st.user;
  }

  function renderAll() { renderHead(); renderWeek(); renderFilters(); renderList(); renderMap(); renderWhere(); }

  /* ---------- mis tarjetas ---------- */
  function renderCards() {
    $("#cardsBody").innerHTML = ORDER.map(p => {
      const cat = DATA.proveedores[p].tarjetas || [];
      const mine = st.cards[p] || [];
      return `<fieldset style="--c:${color(p)}"><legend><i></i>${esc(pname(p))}</legend>` + (cat.length
        ? cat.map(c => `<label><input type="checkbox" data-p="${p}" data-id="${esc(c.id)}" ${mine.includes(c.id) ? "checked" : ""}> ${esc(c.nombre)}</label>`).join("")
        : `<p class="muted">Sin tarjetas que distinguir: los beneficios aplican a todos los clientes.</p>`) + `</fieldset>`;
    }).join("");
    $("#otras").checked = st.otras;
  }

  /* ---------- ubicación ---------- */
  function setUser(pos) {
    st.user = pos;
    if (pos) { st.near = true; store.set("user", pos.source === "gps" ? null : pos); }
    MAP && MAP.setUser(pos);
    if (pos && MAP) MAP.focus(pos.lat, pos.lng, 13);
    renderAll();
  }
  function locate() {
    const s = $("#whereStatus");
    if (!navigator.geolocation) { s.textContent = "Este navegador no entrega ubicación. Elige tu comuna o márcala en el mapa."; return; }
    s.textContent = "Buscando tu ubicación…";
    navigator.geolocation.getCurrentPosition(
      p => setUser({ lat: p.coords.latitude, lng: p.coords.longitude, label: "tu ubicación actual", source: "gps" }),
      () => { s.textContent = "No se pudo obtener tu ubicación. Elige tu comuna o márcala en el mapa."; },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 120000 }
    );
  }
  function comunaLatLng(c) {
    const { W, H, B } = COMUNAS;
    return { lat: B.n - c.c[1] / H * (B.n - B.s), lng: B.w + c.c[0] / W * (B.e - B.w) };
  }

  /* ---------- eventos ---------- */
  function focusBenefit(b, mall) {
    st.active = b.id;
    let u = mall ? mallOf({ centro: mall }) : null;
    if (u) st.spot = "c:" + mall;
    else { u = nearest(b)?.u || locsOf(b)[0]; if (u) st.spot = (mallOf(u) ? "c:" + u.centro : u.lat.toFixed(4) + "," + u.lng.toFixed(4)); }
    const at = u && (mallOf(u) || u);
    if (at && MAP) MAP.focus(at.lat, at.lng, 16);
    renderList(); renderMap();
    if (at && matchMedia("(max-width:900px)").matches) setView("map");
  }
  function bind() {
    $("#week").addEventListener("click", e => { const b = e.target.closest(".wd"); if (!b) return; st.day = +b.dataset.d; st.active = null; st.spot = null; renderAll(); });
    $("#provChips").addEventListener("click", e => {
      const b = e.target.closest(".chip"); if (!b) return; const p = b.dataset.p;
      st.provs.has(p) ? st.provs.delete(p) : st.provs.add(p); store.set("provs", [...st.provs]); renderAll();
    });
    $("#modeChips").addEventListener("click", e => {
      const b = e.target.closest(".chip"); if (!b) return; const m = b.dataset.m;
      st.modes.has(m) ? st.modes.delete(m) : st.modes.add(m); store.set("modes", [...st.modes]); renderAll();
    });
    $("#viewTabs").addEventListener("click", e => { const b = e.target.closest("button"); if (!b) return; st.view = b.dataset.v; store.set("lista", st.view); renderFilters(); renderList(); });
    $("#cat").addEventListener("change", e => { st.cat = e.target.value; renderAll(); });
    $("#q").addEventListener("input", e => { st.q = e.target.value; renderHead(); renderList(); renderMap(); });
    $("#nearToggle").addEventListener("change", e => { st.near = e.target.checked; renderList(); });
    $("#locate").addEventListener("click", locate);
    $("#comuna").addEventListener("change", e => {
      const c = COMUNAS.c.find(x => x.n === e.target.value); if (!c) return;
      setUser({ ...comunaLatLng(c), label: "el centro de " + c.n, source: "comuna" });
    });
    $("#pick").addEventListener("click", () => { MAP && MAP.startPick(); $("#pick").classList.add("on"); $("#whereStatus").textContent = "Toca el mapa donde estás."; setView("map"); });
    $("#list").addEventListener("click", e => {
      if (e.target.id === "showOther") { st.otras = true; store.set("otras", true); renderAll(); return; }
      if (e.target.closest("a")) return;
      const r = e.target.closest(".row2");
      if (r) { const b = DATA.beneficios.find(x => x.id === r.dataset.id); if (b) focusBenefit(b, r.dataset.mall); return; }
      const it = e.target.closest(".item"); if (!it) return;
      focusBenefit(DATA.beneficios.find(x => x.id === it.dataset.id));
    });
    $("#reset").addEventListener("click", () => MAP && MAP.fit());
    $("#vList").addEventListener("click", () => setView("list"));
    $("#vMap").addEventListener("click", () => setView("map"));
    const dlg = $("#cardsDlg");
    $("#cardsBtn").addEventListener("click", () => { renderCards(); dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", ""); });
    $("#cardsClose").addEventListener("click", () => dlg.close ? dlg.close() : dlg.removeAttribute("open"));
    $("#cardsBody").addEventListener("change", e => {
      const c = e.target.closest("input[data-id]"); if (!c) return;
      const a = new Set(st.cards[c.dataset.p] || []);
      c.checked ? a.add(c.dataset.id) : a.delete(c.dataset.id);
      st.cards[c.dataset.p] = [...a]; store.set("cards", st.cards); renderAll();
    });
    $("#otras").addEventListener("change", e => { st.otras = e.target.checked; store.set("otras", st.otras); renderAll(); });
  }
  function setView(v) {
    $("#main").dataset.view = v;
    $("#vList").setAttribute("aria-pressed", v === "list");
    $("#vMap").setAttribute("aria-pressed", v === "map");
    if (v === "map" && MAP?.resize) MAP.resize();
  }

  /* ---------- arranque ---------- */
  async function boot() {
    DATA = window.BB_DATA || await fetch("data/beneficios.json", { cache: "no-cache" }).then(r => r.json());
    SUC = window.BB_SUC || await fetch("data/sucursales.json", { cache: "no-cache" }).then(r => r.ok ? r.json() : { comercios: {}, centros: {} }).catch(() => ({ comercios: {}, centros: {} }));
    COMUNAS = window.BB_COMUNAS || await fetch("comunas.json").then(r => r.json());
    const keys = Object.keys(DATA.proveedores);
    ORDER = [...PREFERRED.filter(p => keys.includes(p)), ...keys.filter(p => !PREFERRED.includes(p))];
    const saved = (store.get("provs", null) || []).filter(p => ORDER.includes(p));
    st.provs = new Set(saved.length ? saved : ORDER);
    buildLocs();
    const urban = ["Santiago", "Providencia", "Las Condes", "Vitacura", "Ñuñoa", "La Reina", "Lo Barnechea", "Macul", "Peñalolén", "La Florida", "San Miguel", "San Joaquín", "Recoleta", "Independencia", "Estación Central", "Maipú", "Puente Alto", "Huechuraba", "Quinta Normal", "La Cisterna", "Conchalí", "Cerrillos", "Pudahuel", "Quilicura", "Renca", "San Bernardo", "El Bosque", "La Granja", "Lo Prado", "Pedro Aguirre Cerda", "San Ramón", "Lo Espejo", "La Pintana", "Cerro Navia"];
    $("#comuna").innerHTML = `<option value="">Elegir comuna</option>` + COMUNAS.c.filter(c => urban.includes(c.n)).map(c => c.n).sort((a, b) => a.localeCompare(b, "es")).map(n => `<option>${esc(n)}</option>`).join("");
    $("#updated").textContent = new Date(DATA.generado + "T12:00").toLocaleDateString("es-CL", { day: "numeric", month: "long", year: "numeric" });
    bind();
    const savedUser = store.get("user", null);
    if (savedUser) { st.user = savedUser; st.near = true; }
    renderAll();

    const factory = window.BB_createMap;
    if (factory) {
      try {
        MAP = await factory($("#map"), {
          comunas: COMUNAS,
          onSpot(key) { st.spot = key; const s = spots().find(x => x.key === key); st.active = s ? s.items[0].id : null; renderList(); renderMap(); },
          onPick(ll) { $("#pick").classList.remove("on"); setUser({ ...ll, label: "el punto que marcaste", source: "mapa" }); }
        });
        if (st.user) MAP.setUser(st.user);
        renderMap();
      } catch (err) {
        $("#map").innerHTML = `<div class="empty"><strong>El mapa no cargó</strong>${esc(err.message || err)}</div>`;
      }
    }
  }
  document.readyState === "loading" ? document.addEventListener("DOMContentLoaded", boot) : boot();
})();
