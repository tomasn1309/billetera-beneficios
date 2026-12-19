import copy
from pipeline.merge import ProviderResult, merge, report_markdown
from pipeline.models import normalize, make_id

CFG = {"min_beneficios": 2, "min_ratio": 0.4, "ausencias_para_retirar": 2, "max_detalle": 5}
HOY = "2026-10-12"


def b(prov, comercio, dias=(0,), **kw):
    x = {"id": make_id(prov, comercio, list(dias)), "proveedor": prov, "comercio": comercio, "categoria": "rest",
         "descuento": "40%", "descuento_valor": 40, "detalle": "", "dias": list(dias), "tarjetas": "CMR",
         "tope": None, "canal": "Presencial", "cadena": True, "direcciones": [], "ubicaciones": [],
         "vigencia_hasta": None, "fuente": "x", "estado": "activo", "origen": "scraper",
         "primer_visto": "2026-10-01", "ultimo_visto": "2026-10-05", "ausencias": 0, "verificado": "2026-10-05"}
    x.update(kw)
    return x


def base(items):
    return {"generado": "2026-10-05", "categorias": {}, "beneficios": items,
            "proveedores": {"fal": {"nombre": "F", "color": "fal"}, "san": {"nombre": "S", "color": "san"}}}


def test_alta_actualizacion_y_ausencia():
    prev = base([b("fal", "Tanta"), b("fal", "Dunkin", (1,)), b("fal", "Papa Johns", (1,))])
    nuevo = [b("fal", "Tanta", descuento="30%"), b("fal", "Dunkin", (1,)), b("fal", "Sushi Nuevo", (2,))]
    data, ret, rep = merge(prev, {"fal": ProviderResult(True, nuevo)}, HOY, CFG)
    ids = {x["id"]: x for x in data["beneficios"]}
    assert ids[make_id("fal", "Tanta", [0])]["descuento"] == "30%"
    assert ids[make_id("fal", "Tanta", [0])]["primer_visto"] == "2026-10-01"
    assert ids[make_id("fal", "Sushi Nuevo", [2])]["primer_visto"] == HOY
    pj = ids[make_id("fal", "Papa Johns", [1])]
    assert pj["ausencias"] == 1 and pj["verificado"] is None and pj["estado"] == "activo"
    assert [c[1] for c in rep.cambios] == [["descuento"]]
    assert not ret
    # segunda corrida sana sin Papa Johns -> baja
    data2, ret2, rep2 = merge(data, {"fal": ProviderResult(True, nuevo)}, "2026-10-19", CFG)
    assert make_id("fal", "Papa Johns", [1]) not in {x["id"] for x in data2["beneficios"]}
    assert ret2[0]["motivo_baja"] == "ya no aparece en la fuente"


def test_proveedor_caido_no_borra_nada():
    prev = base([b("fal", "Tanta"), b("fal", "Dunkin", (1,)), b("san", "Kato", (5,))])
    data, ret, rep = merge(prev, {"fal": ProviderResult(False, error="timeout"), "san": ProviderResult(True, [b("san", "Kato", (5,)), b("san", "Fork", tuple(range(7)))])}, HOY, CFG)
    assert len([x for x in data["beneficios"] if x["proveedor"] == "fal"]) == 2
    assert all(x["ausencias"] == 0 for x in data["beneficios"] if x["proveedor"] == "fal")
    assert rep.proveedores["fal"] == "timeout" and rep.proveedores["san"] == "ok"


def test_caida_brusca_se_trata_como_falla():
    prev = base([b("fal", f"Local {i}") for i in range(10)])
    data, ret, rep = merge(prev, {"fal": ProviderResult(True, [b("fal", "Local 1"), b("fal", "Local 2")])}, HOY, CFG)
    assert len(data["beneficios"]) == 10 and "cayó de 10 a 2" in rep.proveedores["fal"]


def test_vencidos_se_bajan_aunque_el_proveedor_falle():
    prev = base([b("fal", "Tanta", vigencia_hasta="2026-10-10"), b("fal", "Dunkin", (1,))])
    data, ret, rep = merge(prev, {}, HOY, CFG)
    assert [x["comercio"] for x in ret] == ["Tanta"]
    assert "venció" in ret[0]["motivo_baja"]


def test_manual_nunca_se_baja_por_ausencia():
    prev = base([b("fal", "Tanta"), b("fal", "Dunkin", (1,)), b("fal", "Mi favorito", origen="manual")])
    nuevo = [b("fal", "Tanta"), b("fal", "Dunkin", (1,))]
    for d in ("2026-10-12", "2026-10-19", "2026-10-26"):
        prev, _, _ = merge(prev, {"fal": ProviderResult(True, nuevo)}, d, CFG)
    assert "Mi favorito" in [x["comercio"] for x in prev["beneficios"]]


def test_semilla_pasa_a_scraper_sin_reportarse_como_cambio():
    prev = base([b("fal", "Tanta", origen="semilla", detalle="viejo"), b("fal", "Dunkin", (1,))])
    data, _, rep = merge(prev, {"fal": ProviderResult(True, [b("fal", "Tanta", detalle="nuevo"), b("fal", "Dunkin", (1,))])}, HOY, CFG)
    t = [x for x in data["beneficios"] if x["comercio"] == "Tanta"][0]
    assert t["origen"] == "scraper" and t["detalle"] == "nuevo" and not rep.cambios


def test_cambio_de_direccion_obliga_a_regeocodificar():
    prev = base([b("fal", "Tanta", direcciones=["A 1"], ubicaciones=[{"lat": 1, "lng": 1}]), b("fal", "Dunkin", (1,))])
    data, _, _ = merge(prev, {"fal": ProviderResult(True, [b("fal", "Tanta", direcciones=["B 2"]), b("fal", "Dunkin", (1,))])}, HOY, CFG)
    assert [x for x in data["beneficios"] if x["comercio"] == "Tanta"][0]["ubicaciones"] == []


def test_normalize():
    n = normalize({"comercio": "Dunkin'", "descuento": "40%", "categoria": "comida", "dias": [1, 1, 9], "tarjetas": "CMR"}, "fal", "u")
    assert n["dias"] == [1] and n["descuento_valor"] == 40 and n["id"] == "fal-dunkin-1"
    assert normalize({"comercio": "X", "descuento": "90% envío", "dias": [], "categoria": "comida"}, "ent", "u")["descuento_valor"] is None
    assert normalize({"comercio": "X", "descuento": "20%", "categoria": "rest", "region_metropolitana": False}, "fal", "u") is None
    assert normalize({"comercio": "", "descuento": "20%", "categoria": "rest"}, "fal", "u") is None
    assert normalize({"comercio": "Y", "descuento": "20%", "categoria": "otra"}, "fal", "u") is None   # fuera de comida y tiendas
    assert normalize({"comercio": "Z", "descuento": "20%", "categoria": "viajes"}, "fal", "u") is None


def test_reporte():
    prev = base([b("fal", "Tanta"), b("fal", "Dunkin", (1,))])
    _, _, rep = merge(prev, {"fal": ProviderResult(True, [b("fal", "Tanta"), b("fal", "Dunkin", (1,)), b("fal", "Nuevo", (3,))])}, HOY, CFG)
    md = report_markdown(rep, HOY)
    assert "Nuevos (1)" in md and "Nuevo" in md


def test_seccion_no_leida_no_suma_ausencias():
    from pipeline.merge import ProviderResult
    prev = base([b("fal", "Tanta", seccion="Restaurantes"), b("fal", "Dunkin", (1,), seccion="Antojos"), b("fal", "Otro", (2,), seccion="Antojos")])
    # solo se pudo leer "Restaurantes"; lo de "Antojos" no se ve pero tampoco se cuenta como ausente
    res = ProviderResult(True, [b("fal", "Tanta", seccion="Restaurantes"), b("fal", "Nuevo", (3,), seccion="Restaurantes"), b("fal", "Otro2", (4,), seccion="Restaurantes")],
                         completo=False, secciones_ok={"Restaurantes"})
    for d in ("2026-10-12", "2026-10-19", "2026-10-26"):
        prev, ret, rep = merge(prev, {"fal": res}, d, CFG)
        assert not ret
    assert {"Dunkin", "Otro"} <= {x["comercio"] for x in prev["beneficios"]}
    assert all(x["ausencias"] == 0 for x in prev["beneficios"] if x["seccion"] == "Antojos")


def test_sync_catalogo_baja_lo_que_no_interesa():
    from pipeline.merge import sync_catalogo
    provs = {"fal": {"nombre": "F", "color": "fal", "inicio": ["u"], "tarjetas": [{"id": "cmr-elite", "nombre": "Elite", "claves": ["elite"]}], "secciones": [{"nombre": "Restaurantes"}]},
             "itau": {"nombre": "I", "color": "itau", "inicio": ["u2"], "tarjetas": []}}
    prev = base([b("fal", "Tanta"), b("fal", "Viaje", categoria="viajes"), b("san", "Kato")])
    data, ret = sync_catalogo(prev, provs, HOY)
    assert [x["comercio"] for x in data["beneficios"]] == ["Tanta"]
    assert {x["comercio"] for x in ret} == {"Viaje", "Kato"}
    assert "san" not in data["proveedores"] and "itau" in data["proveedores"]
    assert data["proveedores"]["fal"]["tarjetas"] == [{"id": "cmr-elite", "nombre": "Elite"}]
    assert data["beneficios"][0]["modo"] == ["presencial"]       # migración suave desde "canal"


def test_tarjetas_y_modos():
    from pipeline.models import tarjetas_aplicables, limpiar_modos, normalize
    cat = [{"id": "legend", "grupo": "credito", "claves": ["legend"]}, {"id": "black", "grupo": "credito", "claves": ["black"]},
           {"id": "debito", "grupo": "debito", "claves": []}]
    assert tarjetas_aplicables("Tarjeta Legend", cat) == ["legend"]
    assert tarjetas_aplicables("Black y Legend", cat) == ["black", "legend"]
    assert tarjetas_aplicables("Tarjetas de crédito", cat) == ["black", "legend"]
    assert tarjetas_aplicables("Todas las tarjetas", cat) == []
    assert tarjetas_aplicables("", cat) == [] and tarjetas_aplicables("algo raro", cat) == []
    assert limpiar_modos("Presencial y delivery en Rappi") == ["presencial", "delivery"]
    n = normalize({"comercio": "Kobo", "descuento": "30%", "categoria": "comida", "modo": ["online", "xx"], "tarjetas": "Legend"}, "itau", "u", cat)
    assert n["modo"] == ["online"] and n["tarjetas_ids"] == ["legend"] and n["cadena"] is False
