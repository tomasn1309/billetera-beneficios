from pipeline.geocode import Geocoder, locate_all, _dentro


class R:
    def __init__(self, d): self.d = d
    def raise_for_status(self): pass
    def json(self): return self.d


MALL = [[-33.4170, -70.6070], [-33.4170, -70.6040], [-33.4150, -70.6040], [-33.4150, -70.6070]]


class FakeHTTP:
    def __init__(self): self.calls = []
    def post(self, url, data=None, **kw):
        q = data["data"]
        self.calls.append(q)
        if 'shop"="mall' in q:
            return R({"elements": [{"type": "way", "tags": {"name": "Costanera Center", "shop": "mall"},
                                    "geometry": [{"lat": a, "lon": b} for a, b in MALL]}]})
        return R({"elements": [
            {"type": "node", "lat": -33.4160, "lon": -70.6055, "tags": {"name": "Starbucks", "addr:street": "Andrés Bello", "addr:housenumber": "2425", "addr:city": "Providencia"}},
            {"type": "node", "lat": -33.41601, "lon": -70.60551, "tags": {"name": "Starbucks"}},
            {"type": "node", "lat": -33.4300, "lon": -70.6400, "tags": {"name": "Starbucks Reserve"}},
            {"type": "way", "center": {"lat": -33.5180, "lon": -70.5990}, "tags": {"brand": "Starbucks"}}]})
    def get(self, url, params=None, **kw):
        self.calls.append(params["q"])
        return R([{"lat": "-33.5186", "lon": "-70.5986", "display_name": "Mallplaza Vespucio, La Florida, Región Metropolitana de Santiago, Chile", "addresstype": "amenity"}])


def geo(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_GEOCODING_KEY", raising=False)
    g = Geocoder(tmp_path / "c.json"); g.http = FakeHTTP(); g._polite = lambda *a: None
    return g


def test_punto_en_poligono():
    assert _dentro(-33.416, -70.6055, MALL) and not _dentro(-33.43, -70.64, MALL)


def test_todas_las_sucursales_y_centro_comercial(tmp_path, monkeypatch):
    g = geo(tmp_path, monkeypatch)
    bs = [{"id": "a", "comercio": "Starbucks", "cadena": True, "modo": ["presencial"], "ubicaciones": [], "direcciones": []},
          {"id": "b", "comercio": "Starbucks (Entel)", "cadena": True, "modo": ["presencial"], "ubicaciones": [], "direcciones": []},
          {"id": "c", "comercio": "Rappi", "cadena": True, "modo": ["app", "delivery"], "ubicaciones": [], "direcciones": []}]
    idx = locate_all(bs, g)
    suc = idx["comercios"]["starbucks"]
    assert len(suc) == 3                                  # el duplicado a 1 m se descarta; no hay tope de 12
    dentro = [s for s in suc if s.get("centro")]
    assert len(dentro) == 1 and dentro[0]["centro"] == "costanera-center"
    assert idx["centros"]["costanera-center"]["nombre"] == "Costanera Center"
    assert bs[0]["sucursales_key"] == bs[1]["sucursales_key"] == "starbucks"
    assert "sucursales_key" not in bs[2]                  # solo online/delivery: no va al mapa
    assert sum('"name"~' in c for c in g.http.calls) == 1  # "Starbucks" y "Starbucks (Entel)" comparten consulta


def test_direccion_explicita_usa_el_comercio_y_se_cachea(tmp_path, monkeypatch):
    g = geo(tmp_path, monkeypatch)
    bs = [{"id": "t", "comercio": "Tanta", "cadena": False, "modo": ["presencial"], "ubicaciones": [], "direcciones": ["Mallplaza Vespucio, La Florida"]}]
    locate_all(bs, g)
    u = bs[0]["ubicaciones"][0]
    assert u["direccion"].startswith("Mallplaza Vespucio") and "sucursales_key" not in bs[0] or bs[0].get("sucursales_key") is None
    assert g.http.calls[0].startswith("Tanta, Mallplaza")
    g.save(); g2 = Geocoder(tmp_path / "c.json"); g2.http = None
    assert g2.address("Mallplaza Vespucio, La Florida", "Tanta")
