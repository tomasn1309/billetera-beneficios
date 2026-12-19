"""Ubica los beneficios en el mapa: TODAS las sucursales de cada comercio en la Región Metropolitana,
y a qué centro comercial pertenece cada una.

Gratis por defecto (OpenStreetMap):
- Direcciones explícitas            -> Nominatim (máx. 1 consulta por segundo, según su política de uso).
- Todas las sucursales de un local  -> Overpass API (locales con ese nombre o marca dentro de la RM).
- Centros comerciales               -> Overpass (shop=mall con su contorno); cada sucursal que cae dentro
                                       de un contorno queda vinculada a ese centro.
Si existe GOOGLE_GEOCODING_KEY se usan además Google Geocoding y Places para direcciones y cadenas chicas.
Todo queda en data/geocache.json para no repetir búsquedas.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

from .models import clave_comercio, slug

RM_BOUNDS = {"low": {"latitude": -33.65, "longitude": -70.85}, "high": {"latitude": -33.30, "longitude": -70.45}}
BBOX = "-33.65,-70.85,-33.30,-70.45"
SUCURSALES_MAX = 300          # tope por comercio (Overpass)
GOOGLE_MAX = 20               # tope de Places (Google)
REFRESCO_DIAS = 45
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter")


def _dist_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = math.pi / 180
    dx = (lng2 - lng1) * r * math.cos((lat1 + lat2) / 2 * r)
    dy = (lat2 - lat1) * r
    return 6371000 * math.hypot(dx, dy)


def _dentro(lat: float, lng: float, poly: list[list[float]]) -> bool:
    dentro = False
    j = len(poly) - 1
    for i in range(len(poly)):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if (xi > lng) != (xj > lng) and lat < (yj - yi) * (lng - xi) / (xj - xi) + yi:
            dentro = not dentro
        j = i
    return dentro


class Geocoder:
    def __init__(self, cache_path: Path, key: str | None = None):
        self.key = key or os.environ.get("GOOGLE_GEOCODING_KEY")
        self.path = cache_path
        self.cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
        contacto = os.environ.get("BB_CONTACTO") or ("https://github.com/" + os.environ.get("GITHUB_REPOSITORY", "billetera-beneficios"))
        self.http = httpx.Client(timeout=90, headers={"User-Agent": f"billetera-beneficios/1.0 ({contacto})"})
        self._last = 0.0
        self._centros: list[dict] | None = None
        self.centros_usados: dict[str, dict] = {}

    def _polite(self, gap: float = 1.1) -> None:
        wait = self._last + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def save(self) -> None:
        self.path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=None, sort_keys=True, separators=(",", ":")), encoding="utf-8")

    def _fresh(self, k: str) -> bool:
        hit = self.cache.get(k)
        return bool(hit) and hit.get("fecha", "1970-01-01") >= str(date.today() - timedelta(days=REFRESCO_DIAS))

    # ---------- direcciones ----------
    def address(self, addr: str, comercio: str | None = None) -> dict | None:
        """Ubica una dirección. Si es corta (solo comuna o mall) conviene pasar el comercio."""
        k = "addr:" + addr.lower() if not comercio else f"addrc:{comercio.lower()}|{addr.lower()}"
        if k in self.cache:
            return self.cache[k]["r"]
        res = None
        if self.key:
            res = self._google_address(addr)
        else:
            if comercio:
                res = self._nominatim(f"{comercio}, {addr}")
            res = res or self._nominatim(addr)
        self.cache[k] = {"r": res, "fecha": str(date.today())}
        return res

    def _google_address(self, addr: str) -> dict | None:
        r = self.http.get("https://maps.googleapis.com/maps/api/geocode/json",
                          params={"address": addr + ", Región Metropolitana, Chile", "key": self.key, "region": "cl", "language": "es"}).json()
        if r.get("status") != "OK":
            return None
        g = r["results"][0]
        loc = g["geometry"]["location"]
        return {"nombre": addr.split(",")[0], "direccion": g["formatted_address"].replace(", Chile", ""),
                "lat": round(loc["lat"], 6), "lng": round(loc["lng"], 6),
                "aprox": g["geometry"].get("location_type") not in ("ROOFTOP", "RANGE_INTERPOLATED")}

    def _nominatim(self, addr: str) -> dict | None:
        self._polite()
        try:
            r = self.http.get("https://nominatim.openstreetmap.org/search", params={
                "q": addr + ", Región Metropolitana, Chile", "format": "jsonv2", "limit": 1, "countrycodes": "cl",
                "viewbox": "-70.85,-33.30,-70.45,-33.65", "bounded": 1, "accept-language": "es"})
            r.raise_for_status()
            hits = r.json()
        except Exception:  # noqa: BLE001
            return None
        if not hits:
            return None
        h = hits[0]
        return {"nombre": addr.split(",")[0], "direccion": h.get("display_name", addr).split(", Región Metropolitana")[0],
                "lat": round(float(h["lat"]), 6), "lng": round(float(h["lon"]), 6),
                "aprox": h.get("addresstype") not in ("building", "house", "amenity", "shop")}

    # ---------- sucursales ----------
    def branches(self, comercio: str) -> list[dict]:
        k = "suc2:" + comercio.lower()
        if self._fresh(k):
            return self.cache[k]["r"]
        res = self._places(comercio) if self.key else []
        if len(res) < 3:                      # Places da pocos; OSM completa
            for o in self._overpass(comercio):
                if not any(_dist_m(o["lat"], o["lng"], x["lat"], x["lng"]) < 40 for x in res):
                    res.append(o)
        for x in res:
            self._vincular_centro(x)
        # si Overpass falló no se guarda en caché vacío: se reintenta en la próxima corrida
        if res or not self._overpass_fallo:
            self.cache[k] = {"r": res, "fecha": str(date.today())}
        return res

    _overpass_fallo = False

    def _places(self, comercio: str) -> list[dict]:
        r = self.http.post(
            "https://places.googleapis.com/v1/places:searchText",
            headers={"X-Goog-Api-Key": self.key, "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location,places.businessStatus"},
            json={"textQuery": f"{comercio} Santiago", "languageCode": "es", "regionCode": "CL",
                  "maxResultCount": GOOGLE_MAX, "locationRestriction": {"rectangle": RM_BOUNDS}},
        ).json()
        res = []
        for p in r.get("places", []):
            if p.get("businessStatus", "OPERATIONAL") != "OPERATIONAL":
                continue
            name = p.get("displayName", {}).get("text", comercio)
            if comercio.split()[0].lower() not in name.lower():
                continue  # descarta resultados que no son la cadena
            res.append({"nombre": name, "direccion": p.get("formattedAddress", "").replace(", Chile", ""),
                        "lat": round(p["location"]["latitude"], 6), "lng": round(p["location"]["longitude"], 6), "aprox": False})
        return res

    def _post_overpass(self, q: str) -> list[dict] | None:
        for url in OVERPASS:
            self._polite(2.0)
            try:
                r = self.http.post(url, data={"data": q})
                r.raise_for_status()
                return r.json().get("elements", [])
            except Exception:  # noqa: BLE001
                continue
        return None

    def _overpass(self, comercio: str) -> list[dict]:
        limpio = re.sub(r"\(.*?\)", "", comercio).replace("'", "").replace('"', "").strip()
        name = re.sub(r"([.^$*+?()\[\]{}|])", r"\\\\\1", limpio)  # escapa para regex dentro de un string Overpass
        patron = f"^{name}( |$)" if len(limpio) < 5 else f"^{name}"
        q = (f'[out:json][timeout:60];(nwr["name"~"{patron}",i]({BBOX});nwr["brand"~"{patron}",i]({BBOX}););'
             f"out center {SUCURSALES_MAX * 2};")
        els = self._post_overpass(q)
        self._overpass_fallo = els is None
        out: list[dict] = []
        for e in els or []:
            t = e.get("tags", {})
            if t.get("shop") == "mall":
                continue
            lat, lng = e.get("lat") or e.get("center", {}).get("lat"), e.get("lon") or e.get("center", {}).get("lon")
            if lat is None or any(_dist_m(lat, lng, o["lat"], o["lng"]) < 40 for o in out):
                continue
            calle = " ".join(x for x in (t.get("addr:street"), t.get("addr:housenumber")) if x)
            comuna = t.get("addr:city") or t.get("addr:suburb") or ""
            out.append({"nombre": t.get("name", comercio), "direccion": ", ".join(x for x in (calle, comuna) if x) or t.get("name", comercio),
                        "lat": round(lat, 6), "lng": round(lng, 6), "aprox": False})
            if len(out) >= SUCURSALES_MAX:
                break
        return out

    # ---------- centros comerciales ----------
    def centros(self) -> list[dict]:
        if self._centros is not None:
            return self._centros
        k = "centros:rm"
        if self._fresh(k):
            self._centros = self.cache[k]["r"]
            return self._centros
        q = (f'[out:json][timeout:90];(way["shop"="mall"]({BBOX});relation["shop"="mall"]({BBOX});node["shop"="mall"]({BBOX}););'
             "out geom tags;")
        els = self._post_overpass(q)
        out: list[dict] = []
        for e in els or []:
            nombre = (e.get("tags") or {}).get("name")
            if not nombre:
                continue
            pts: list[list[float]] = []
            if e["type"] == "node":
                lat, lng = e["lat"], e["lon"]
            else:
                geoms = [e["geometry"]] if e.get("geometry") else [m["geometry"] for m in e.get("members", [])
                                                                   if m.get("role") == "outer" and m.get("geometry")][:1]
                pts = [[round(p["lat"], 5), round(p["lon"], 5)] for g in geoms for p in g]
                if not pts:
                    continue
                lat = sum(p[0] for p in pts) / len(pts)
                lng = sum(p[1] for p in pts) / len(pts)
            out.append({"slug": slug(nombre), "nombre": nombre, "lat": round(lat, 5), "lng": round(lng, 5), "poly": pts})
        if out or els is not None:
            self.cache[k] = {"r": out, "fecha": str(date.today())}
        self._centros = out
        return out

    def centro_de(self, lat: float, lng: float) -> dict | None:
        mejor, mejor_d = None, 1e9
        for c in self.centros():
            if c["poly"]:
                if _dentro(lat, lng, c["poly"]):
                    return c
                d = min(_dist_m(lat, lng, p[0], p[1]) for p in c["poly"])
                lim = 35
            else:
                d, lim = _dist_m(lat, lng, c["lat"], c["lng"]), 80
            if d < lim and d < mejor_d:
                mejor, mejor_d = c, d
        return mejor

    def registrar_centros(self, locs: list[dict]) -> None:
        """Anota los centros que aparecen en estas ubicaciones (también si vienen del caché)."""
        slugs = {x["centro"] for x in locs if x.get("centro")} - set(self.centros_usados)
        if slugs:
            for c in self.centros():
                if c["slug"] in slugs:
                    self.centros_usados[c["slug"]] = {"nombre": c["nombre"], "lat": c["lat"], "lng": c["lng"]}

    def _vincular_centro(self, loc: dict) -> None:
        c = self.centro_de(loc["lat"], loc["lng"])
        if c:
            loc["centro"] = c["slug"]
            self.centros_usados[c["slug"]] = {"nombre": c["nombre"], "lat": c["lat"], "lng": c["lng"]}
        else:
            loc.pop("centro", None)


def _solo_online(b: dict) -> bool:
    modo = b.get("modo") or []
    return bool(modo) and "presencial" not in modo


def locate_all(beneficios: list[dict], geo: Geocoder, buscar_sucursales: bool = True, presupuesto_s: float = 3000) -> dict:
    """Completa `ubicaciones` (direcciones que da el banco) y arma el índice de sucursales por comercio.

    Devuelve {"comercios": {clave: [sucursales]}, "centros": {slug: {nombre, lat, lng}}}.
    Cada beneficio queda con `sucursales_key` si tiene sucursales en el índice."""
    comercios: dict[str, list[dict]] = {}
    t_fin = time.monotonic() + presupuesto_s
    consultas = 0
    for b in beneficios:
        if _solo_online(b):
            continue
        if not b.get("ubicaciones"):
            locs = [x for x in (geo.address(a, b["comercio"]) for a in b.get("direcciones") or []) if x]
            for x in locs:
                geo._vincular_centro(x)
            if locs:
                b["ubicaciones"] = locs
        if buscar_sucursales and (b.get("cadena") or not b.get("ubicaciones")):
            clave = clave_comercio(b["comercio"])
            if clave not in comercios:
                if time.monotonic() > t_fin:      # sin tiempo: lo que falte se completa en la próxima corrida
                    continue
                comercios[clave] = geo.branches(b["comercio"])
                consultas += 1
                if consultas % 8 == 0:
                    geo.save()                    # no perder lo avanzado si la corrida se corta
                geo.registrar_centros(comercios[clave])
            if comercios[clave]:
                b["sucursales_key"] = clave
            else:
                b.pop("sucursales_key", None)
        else:
            b.pop("sucursales_key", None)
        geo.registrar_centros(b.get("ubicaciones") or [])
    return {"comercios": {k: v for k, v in comercios.items() if v}, "centros": dict(geo.centros_usados)}
