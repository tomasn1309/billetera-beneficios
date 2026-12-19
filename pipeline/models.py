"""Esquema y normalización de beneficios.

Solo interesan dos tipos de beneficio: comida (restaurantes, comida rápida, cafés, delivery) y
tiendas de consumo. Todo lo demás (viajes, bencina, salud, entretención…) se descarta.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

CATEGORIAS = {
    "rest": "Restaurantes y bares",
    "comida": "Comida rápida, café y delivery",
    "compras": "Tiendas y marcas",
}
MODOS = {
    "presencial": "En el local",
    "online": "En el sitio web",
    "delivery": "Delivery",
    "app": "Con la app",
}
TODOS_LOS_DIAS = [0, 1, 2, 3, 4, 5, 6]


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", norm(s)).strip("-")


def dias_firma(dias: list[int]) -> str:
    if sorted(set(dias)) == TODOS_LOS_DIAS:
        return "diario"
    return "".join(str(d) for d in sorted(set(dias)))


def make_id(proveedor: str, comercio: str, dias: list[int]) -> str:
    return f"{proveedor}-{slug(comercio)}-{dias_firma(dias)}"


def clave_comercio(comercio: str) -> str:
    """Clave para buscar sucursales: 'Starbucks (Costanera)' y 'Starbucks' comparten locales."""
    return slug(re.sub(r"\(.*?\)", "", comercio))


def _pct_value(descuento: str) -> int | None:
    if not descuento or "envío" in descuento.lower() or descuento.strip().startswith("+"):
        return None
    m = re.search(r"(\d{1,3})\s*%", descuento)
    return int(m.group(1)) if m and int(m.group(1)) <= 100 else None


# ---------- modo de uso ----------
def modos_desde_texto(texto: str) -> list[str]:
    t = norm(texto)
    out = []
    if re.search(r"presencial|en el local|en local|en tienda|en sucursal|restaurante", t):
        out.append("presencial")
    if re.search(r"delivery|despacho|a domicilio|rappi|pedidosya|pedidos ya|uber eats|cornershop", t):
        out.append("delivery")
    if re.search(r"online|sitio web|pagina web|web |e-commerce|ecommerce|www\.", t):
        out.append("online")
    if re.search(r"\bapp\b|aplicacion|cupon|qr|codigo", t):
        out.append("app")
    return out


def limpiar_modos(valor: Any) -> list[str]:
    if isinstance(valor, str):
        valor = modos_desde_texto(valor)
    return [m for m in MODOS if m in (valor or [])]


# ---------- tarjetas ----------
GRUPOS = {"credito": ("credito", "cmr"), "debito": ("debito", "redcompra")}
GENERICOS = ("todas las tarjetas", "todos los clientes", "cualquier tarjeta", "todos nuestros clientes", "todas nuestras tarjetas")


def tarjetas_aplicables(texto: str, catalogo: list[dict]) -> list[str]:
    """ids de tarjetas del catálogo que cumplen el texto del beneficio.
    Lista vacía = aplica a todas (o no se puede saber: se muestra siempre)."""
    t = norm(texto)
    if not catalogo or not t or any(g in t for g in GENERICOS):
        return []
    ids = set()
    for c in catalogo:
        if any(norm(k) in t for k in c.get("claves", [])):
            ids.add(c["id"])
        grupo = c.get("grupo")
        if grupo and any(w in t for w in GRUPOS.get(grupo, ())):
            ids.add(c["id"])
    if len(ids) == len(catalogo):
        return []
    return sorted(ids)


def normalize(raw: dict[str, Any], proveedor: str, fuente: str, catalogo: list[dict] | None = None) -> dict[str, Any] | None:
    """Convierte la salida del extractor en un beneficio válido, o None si no sirve."""
    comercio = (raw.get("comercio") or "").strip()
    descuento = (raw.get("descuento") or "").strip()
    if not comercio or not descuento:
        return None
    if raw.get("categoria") not in CATEGORIAS:
        return None  # fuera de las categorías de interés (comida y tiendas)
    modo = limpiar_modos(raw.get("modo")) or limpiar_modos(raw.get("canal"))
    if raw.get("region_metropolitana") is False and "online" not in modo and not raw.get("online"):
        return None  # fuera de Santiago y solo presencial
    dias = sorted({int(d) for d in raw.get("dias") or [] if str(d).isdigit() and 0 <= int(d) <= 6}) or TODOS_LOS_DIAS
    vig = raw.get("vigencia_hasta")
    if vig and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(vig)):
        vig = None
    direcciones = [d.strip() for d in raw.get("direcciones") or [] if isinstance(d, str) and len(d.strip()) > 3][:15]
    solo_online = bool(modo) and not ({"presencial"} & set(modo))
    tarjetas = (raw.get("tarjetas") or "").strip()[:90]
    return {
        "id": make_id(proveedor, comercio, dias),
        "proveedor": proveedor,
        "comercio": comercio[:80],
        "categoria": raw["categoria"],
        "descuento": descuento[:24],
        "descuento_valor": _pct_value(descuento),
        "detalle": (raw.get("detalle") or "").strip()[:280],
        "como_usar": (raw.get("como_usar") or "").strip()[:200],
        "dias": dias,
        "tarjetas": tarjetas,
        "tarjetas_ids": tarjetas_aplicables(tarjetas, catalogo or []),
        "tope": (raw.get("tope") or None),
        "canal": (raw.get("canal") or None),
        "modo": modo,
        "seccion": (raw.get("seccion") or None),
        "cadena": bool(raw.get("cadena")) or (not direcciones and not solo_online),
        "direcciones": direcciones,
        "ubicaciones": [],
        "vigencia_hasta": vig,
        "fuente": raw.get("url") or fuente,
    }


CAMPOS_ACTUALIZABLES = [
    "comercio", "categoria", "descuento", "descuento_valor", "detalle", "como_usar", "dias", "tarjetas",
    "tarjetas_ids", "tope", "canal", "modo", "seccion", "cadena", "vigencia_hasta", "fuente", "direcciones",
]


def enriquecer(b: dict, catalogo: list[dict] | None = None) -> dict:
    """Completa campos nuevos en beneficios antiguos (migración suave)."""
    b.setdefault("como_usar", "")
    if "modo" not in b:
        texto = (b.get("canal") or "") + " " + (b.get("detalle") or "")
        modo = limpiar_modos(texto)
        if not modo:   # datos antiguos sin canal: "pagando con Copec Pay" se usa en el local, pagando desde la app
            modo = ["presencial", "app"] if "copec pay" in norm(texto) else ["presencial"]
        b["modo"] = modo
    if "tarjetas_ids" not in b:
        b["tarjetas_ids"] = tarjetas_aplicables(b.get("tarjetas") or "", catalogo or [])
    return b
