"""Corrida completa: descargar -> extraer -> fusionar -> ubicar -> guardar -> reportar.

    python -m pipeline.run                    # todos los proveedores
    python -m pipeline.run --solo fal,cop     # algunos
    python -m pipeline.run --dry-run          # no escribe data/
    python -m pipeline.run --desde-cache      # reusa data/raw (no descarga)
    python -m pipeline.run --solo-ubicar      # solo vuelve a buscar sucursales y centros comerciales

Cada corrida deja data/diagnostico/<proveedor>.json con lo que pasó (páginas, secciones, errores):
es lo primero que hay que mirar si algo falla.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .fetch import Page, fetch_provider
from .merge import ProviderResult, merge, report_markdown, sync_catalogo
from .models import CATEGORIAS, normalize

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def load_json(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def dump_json(p: Path, obj, compacto: bool = False) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    if compacto:
        p.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    else:
        p.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def secciones_leidas(diag: dict, src: dict) -> tuple[set[str], bool]:
    ok = {n for n, estado in diag.get("secciones", {}).items() if estado.startswith(("url", "enlace", "pestaña"))}
    todas = {s["nombre"] for s in src.get("secciones", [])}
    return ok, (not todas) or todas <= ok


def run_provider(key: str, src: dict, cfg: dict, hoy: str, desde_cache: bool) -> tuple[ProviderResult, dict]:
    raw_dir = DATA / "raw" / key
    diag: dict = {"proveedor": key, "fecha": hoy}
    try:
        if desde_cache and (raw_dir / "pages.json").exists():
            pages = [Page(**p) for p in load_json(raw_dir / "pages.json", [])]
            fdiag = load_json(raw_dir / "diag.json", {})
        else:
            pages, fdiag = asyncio.run(fetch_provider(src, cfg))
            raw_dir.mkdir(parents=True, exist_ok=True)
            dump_json(raw_dir / "pages.json", [p.__dict__ for p in pages])
            dump_json(raw_dir / "diag.json", fdiag)
        diag["descarga"] = fdiag
        ok_pages = [p for p in pages if p.ok]
        if not ok_pages:
            errs = "; ".join(f"{p.url}: {p.error}" for p in pages)
            return ProviderResult(False, error=f"ninguna página descargó ({errs})"[:400]), diag
        from .extract import extract
        ediag: dict = {}
        try:
            raw_items = extract(ok_pages, src["nombre"], src["tarjetas_del_usuario"], hoy,
                                secciones=[s["nombre"] for s in src.get("secciones", [])], diag=ediag)
        finally:
            diag["extraccion"] = ediag
        dump_json(raw_dir / "extraidos.json", raw_items)
        catalogo = src.get("tarjetas", [])
        items = {}
        descartados = {"fuera_de_categoria": 0, "invalidos": 0}
        for r in raw_items:
            n = normalize(r, key, src["inicio"][0], catalogo)
            if n is None:
                descartados["fuera_de_categoria" if r.get("categoria") not in CATEGORIAS else "invalidos"] += 1
            else:
                items.setdefault(n["id"], n)
        diag["resultado"] = {"beneficios": len(items), **descartados,
                             "por_categoria": {c: sum(1 for i in items.values() if i["categoria"] == c) for c in CATEGORIAS}}
        leidas, completo = secciones_leidas(fdiag, src)
        return ProviderResult(True, list(items.values()), completo=completo, secciones_ok=leidas), diag
    except Exception as e:  # noqa: BLE001 — un proveedor caído no debe botar la corrida
        diag["error"] = f"{type(e).__name__}: {e}"[:400]
        return ProviderResult(False, error=diag["error"]), diag


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo", help="proveedores separados por coma")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--desde-cache", action="store_true")
    ap.add_argument("--sin-geocoding", action="store_true")
    ap.add_argument("--solo-ubicar", action="store_true", help="no descarga: solo busca sucursales y centros comerciales")
    a = ap.parse_args(argv)

    hoy = datetime.now(ZoneInfo("America/Santiago")).date().isoformat()
    sources = yaml.safe_load((ROOT / "pipeline" / "sources.yaml").read_text(encoding="utf-8"))
    cfg = sources["defaults"]
    provs = sources["proveedores"]
    keys = [] if a.solo_ubicar else (a.solo.split(",") if a.solo else list(provs))

    prev = load_json(DATA / "beneficios.json", None) or {"generado": hoy, "beneficios": [], "proveedores": {}}
    prev, retirados_sync = sync_catalogo(prev, provs, hoy)
    if retirados_sync:
        print(f"→ catálogo alineado con sources.yaml: {len(retirados_sync)} beneficios fuera de tus categorías o proveedores dados de baja")

    results, diags = {}, {}
    for k in keys:
        print(f"→ {k}: descargando y extrayendo…", flush=True)
        results[k], diags[k] = run_provider(k, provs[k], cfg, hoy, a.desde_cache)
        r = results[k]
        print(f"  {'ok' if r.ok else 'FALLA'}: {len(r.items)} beneficios {'' if r.ok else '— ' + (r.error or '')}", flush=True)

    manual = [m for m in load_json(DATA / "manual.json", {"beneficios": []})["beneficios"]
              if m.get("proveedor") in provs and m.get("categoria") in CATEGORIAS]
    data, retired, rep = merge(prev, results, hoy, cfg, manual)
    retired = retirados_sync + retired
    for k in provs:
        if k not in keys:
            rep.proveedores[k] = "no incluido en esta corrida"

    indice = load_json(DATA / "sucursales.json", {"comercios": {}, "centros": {}})
    if not a.sin_geocoding:
        from .geocode import Geocoder, locate_all
        geo = Geocoder(DATA / "geocache.json")
        indice = locate_all(data["beneficios"], geo, presupuesto_s=cfg.get("presupuesto_ubicar_s", 900))
        indice["generado"] = hoy
        if not a.dry_run:
            geo.save()
        n_suc = sum(len(v) for v in indice["comercios"].values())
        print(f"  sucursales ubicadas: {n_suc} en {len(indice['comercios'])} comercios; {len(indice['centros'])} centros comerciales")

    md = report_markdown(rep, hoy)
    print(md)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(md, encoding="utf-8")

    # estado de salud: cuenta fallas consecutivas para abrir un issue desde el workflow
    estado = load_json(DATA / "estado.json", {"proveedores": {}})
    estado["proveedores"] = {k: v for k, v in estado["proveedores"].items() if k in provs}
    for k, s in rep.proveedores.items():
        e = estado["proveedores"].setdefault(k, {"fallas_consecutivas": 0})
        if s == "ok":
            e.update(fallas_consecutivas=0, ultimo_ok=hoy, ultimo_error=None)
        elif k in keys:
            e["fallas_consecutivas"] += 1
            e["ultimo_error"] = s
    estado["ultima_corrida"] = hoy

    if a.dry_run:
        print("(dry-run: no se escribió nada)")
        return 0
    dump_json(DATA / "beneficios.json", data)
    dump_json(DATA / "sucursales.json", indice, compacto=True)
    hist = load_json(DATA / "retirados.json", {"beneficios": []})
    hist["beneficios"] = (retired + hist["beneficios"])[:500]
    dump_json(DATA / "retirados.json", hist)
    dump_json(DATA / "estado.json", estado)
    for k, d in diags.items():
        dump_json(DATA / "diagnostico" / f"{k}.json", d)
    (DATA / "cambios").mkdir(exist_ok=True)
    (DATA / "cambios" / f"{hoy}.md").write_text(md, encoding="utf-8")
    alertas = [k for k, e in estado["proveedores"].items() if e["fallas_consecutivas"] >= 2]
    if alertas:
        (DATA / "ALERTA.txt").write_text(
            "Proveedores con 2+ corridas fallidas seguidas: " + ", ".join(
                f"{k} ({estado['proveedores'][k]['ultimo_error']})" for k in alertas) + "\n", encoding="utf-8")
    elif (DATA / "ALERTA.txt").exists():
        (DATA / "ALERTA.txt").unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
