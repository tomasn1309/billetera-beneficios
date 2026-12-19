"""Convierte el texto de las páginas en beneficios estructurados con un modelo de lenguaje (Gemini o Claude).

Usar un modelo en vez de selectores CSS hace que el pipeline siga funcionando cuando un banco
rediseña su sitio: solo depende de que el texto del beneficio siga visible en la página.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Iterable

from .fetch import Page
from .models import CATEGORIAS, MODOS

CHUNK = 45000
# Motor de extracción: "gemini" (gratis con una key de Google AI Studio) o "anthropic" (pagado).
# Por defecto usa el que tenga key disponible, prefiriendo Gemini.
GEMINI_MODEL = os.environ.get("BB_GEMINI_MODEL", "")  # vacío = elegir automáticamente
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_RESPALDO = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-flash-lite", "gemini-flash-latest", "gemini-flash-lite-latest"]
ANTHROPIC_MODEL = os.environ.get("BB_MODEL", "claude-sonnet-5-5")
GEMINI_PAUSA_S = float(os.environ.get("BB_GEMINI_PAUSA", "7"))  # respeta ~10 solicitudes/minuto del plan gratis

_PROPS = {
    "comercio": {"type": "string", "description": "Nombre del comercio o marca, sin el porcentaje."},
    "categoria": {"type": "string", "enum": list(CATEGORIAS) + ["otra"]},
    "descuento": {"type": "string", "description": "Muy corto: '40%', 'hasta 30%', '2x1', '6 cuotas s/i'."},
    "detalle": {"type": "string", "description": "Una o dos frases con condiciones clave (horario, exclusiones, qué incluye)."},
    "como_usar": {"type": "string", "description": "Cómo se aprovecha, en una frase: 'Paga con tu tarjeta en el local', 'Pide por Rappi con el código X', 'Activa el cupón en la App Entel y muéstralo en caja'."},
    "modo": {"type": "array", "items": {"type": "string", "enum": list(MODOS)},
             "description": "presencial = en el local; online = comprando en el sitio web del comercio; delivery = pedido a domicilio; app = hay que activar/mostrar el beneficio en la app del banco o de Entel."},
    "dias": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 6},
             "description": "0=lunes … 6=domingo. Todos si aplica todos los días."},
    "tarjetas": {"type": "string", "description": "Qué tarjetas o tipo de cliente lo obtienen, con las palabras de la página (p. ej. 'Tarjetas Black y Legend'). Vacío si aplica a todas."},
    "tope": {"type": ["string", "null"]},
    "canal": {"type": ["string", "null"], "description": "Presencial, Online, Delivery, App, o combinación."},
    "vigencia_hasta": {"type": ["string", "null"], "description": "YYYY-MM-DD si la página lo indica."},
    "cadena": {"type": "boolean", "description": "true si aplica en muchos locales de una cadena."},
    "direcciones": {"type": "array", "items": {"type": "string"},
                    "description": "Direcciones o locales específicos con comuna, si la página los nombra (centros comerciales incluidos)."},
    "region_metropolitana": {"type": "boolean", "description": "false si es solo para regiones fuera de Santiago."},
    "seccion": {"type": ["string", "null"], "description": "Sección del sitio de donde salió (la que indica el bloque)."},
    "url": {"type": ["string", "null"], "description": "URL de la página donde aparece."},
}
TOOL = {
    "name": "registrar_beneficios",
    "description": "Registra los beneficios vigentes encontrados en las páginas.",
    "input_schema": {
        "type": "object",
        "properties": {"beneficios": {"type": "array", "items": {
            "type": "object", "properties": _PROPS,
            "required": ["comercio", "categoria", "descuento", "dias", "modo"]}}},
        "required": ["beneficios"],
    },
}

PROMPT = """Eres un extractor de datos. Hoy es {hoy}. Abajo está el texto de páginas públicas de beneficios de {proveedor}.
Cada bloque dice de qué SECCIÓN del sitio viene. Solo interesan estas secciones: {secciones}.
Tarjetas posibles del usuario: {tarjetas}.

Extrae SOLO beneficios concretos y vigentes de comida y tiendas de consumo, uno por comercio y condición.
Categorías (campo categoria):
- rest: restaurantes, bares, restobares y cafés con carta de cocina.
- comida: comida rápida, cafeterías, heladerías, panaderías, pastelerías y apps o servicios de delivery de comida.
- compras: tiendas de ropa, calzado, tecnología, hogar y deporte, supermercados, farmacias y marcas de consumo.
- otra: cualquier otra cosa (viajes, bencina, salud, entretención, seguros, servicios financieros, cuotas sin una tienda concreta).
Reglas:
- Ignora lo vencido, menús de navegación, publicidad de productos financieros y requisitos legales genéricos.
- Si un mismo comercio tiene condiciones distintas según el día o la tarjeta, registra una fila por cada combinación.
- "modo": cómo se aprovecha (presencial, online, delivery, app). Si la página no lo dice, deduce solo lo evidente.
- "como_usar": una frase práctica con el paso que debe hacer el usuario.
- "tarjetas": copia lo que diga la página sobre qué tarjetas o clientes califican; vacío si no distingue.
- Si la página dice "todos los días" o no menciona días, usa los 7 días.
- Los bloques "DATOS JSON" son respuestas internas del sitio: úsalas como fuente de datos igual que el texto.
- No inventes datos: si algo no aparece, déjalo vacío o null.
{salida}

{paginas}"""


def chunks(pages: Iterable[Page]) -> list[str]:
    out, cur = [], ""
    for p in pages:
        if not p.ok or len(p.text.strip()) < 80:
            continue
        sec = f"SECCIÓN: {p.seccion} · " if p.seccion else ""
        tipo = "DATOS JSON " if getattr(p, "tipo", "html") == "json" else ""
        block = f"=== {tipo}{sec}{p.url} ===\n{p.text.strip()}\n\n"
        while len(block) > CHUNK:  # páginas enormes se parten
            out.append(block[:CHUNK])
            block = f"=== {tipo}{sec}{p.url} (cont.) ===\n" + block[CHUNK - 1500:]
        if len(cur) + len(block) > CHUNK and cur:
            out.append(cur)
            cur = ""
        cur += block
    if cur:
        out.append(cur)
    return out


def parse_tool_response(content: list[Any]) -> list[dict]:
    for block in content:
        btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
        if btype == "tool_use":
            inp = getattr(block, "input", None) or block.get("input")
            if isinstance(inp, str):
                inp = json.loads(inp)
            return list(inp.get("beneficios", []))
    return []


SALIDA_TOOL = "Llama a la herramienta registrar_beneficios una sola vez con todos los resultados."
SALIDA_JSON = ('Responde SOLO con un objeto JSON de la forma {"beneficios": [ ... ]}, donde cada elemento tiene estos campos: '
               + json.dumps(_PROPS, ensure_ascii=False))


def backend() -> str:
    pedido = os.environ.get("BB_EXTRACTOR", "").lower()
    if pedido in ("gemini", "anthropic"):
        return pedido
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    raise RuntimeError("Falta GEMINI_API_KEY (gratis en aistudio.google.com) o ANTHROPIC_API_KEY.")


def _rescatar(text: str) -> list[dict]:
    """Si la respuesta se cortó a la mitad, recupera los beneficios que sí quedaron completos."""
    i = text.find("[", text.find('"beneficios"'))
    if i < 0:
        return []
    dec, out, pos = json.JSONDecoder(), [], i + 1
    sep = re.compile(r"\s*,?\s*")
    while True:
        pos = sep.match(text, pos).end()
        if pos >= len(text) or text[pos] != "{":
            break
        try:
            obj, pos = dec.raw_decode(text, pos)
        except json.JSONDecodeError:
            break
        out.append(obj)
    return out


def parse_json_text(text: str) -> list[dict]:
    """Lee {"beneficios": [...]} aunque venga envuelto en ```json ... ```, con texto alrededor o cortado."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return []
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return _rescatar(text[start:])
    return list(obj.get("beneficios", [])) if isinstance(obj, dict) else []


_modelos: list[str] | None = None   # modelos disponibles, en orden de preferencia
_agotados: set[str] = set()         # modelos sin cuota en esta corrida


def _ordenar_modelos(nombres: list[str]) -> list[str]:
    malos = ("image", "tts", "live", "audio", "embedding", "exp", "thinking", "robotics", "computer")
    flash = [n for n in nombres if "flash" in n and not any(m in n for m in malos)]
    def clave(n):
        v = re.search(r"(\d+(?:\.\d+)?)", n)
        return ("preview" in n, "lite" in n, -(float(v.group(1)) if v else 0), n)
    return sorted(set(flash), key=clave)


def _gemini_modelos(http) -> list[str]:
    global _modelos
    if GEMINI_MODEL:
        return [GEMINI_MODEL]
    if _modelos is None:
        try:
            r = http.get(f"{GEMINI_BASE}/models", headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, params={"pageSize": 200})
            nombres = [m["name"].split("/")[-1] for m in r.json().get("models", [])
                       if "generateContent" in m.get("supportedGenerationMethods", [])]
        except Exception:  # noqa: BLE001
            nombres = []
        _modelos = _ordenar_modelos(nombres) or list(GEMINI_RESPALDO)
        print(f"  modelos Gemini a probar: {', '.join(_modelos[:5])}", flush=True)
    return _modelos


def _espera_sugerida(body: str, defecto: float) -> float:
    m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', body)
    return min(float(m.group(1)) + 2, 90) if m else defecto


def _gemini(prompt: str, http=None) -> list[dict]:
    import httpx
    http = http or httpx.Client(timeout=httpx.Timeout(150, connect=20))
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1, "maxOutputTokens": 24000}}
    ultimo = "sin respuesta"
    for modelo in _gemini_modelos(http):
        if modelo in _agotados:
            continue
        # los modelos 2.5 "piensan" antes de responder y eso era lo que se pasaba de tiempo: se apaga
        cuerpo = body if "2.5" not in modelo else {**body, "generationConfig": {**body["generationConfig"], "thinkingConfig": {"thinkingBudget": 0}}}
        for intento in range(3):
            try:
                r = http.post(f"{GEMINI_BASE}/models/{modelo}:generateContent",
                              headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, json=cuerpo)
            except httpx.TimeoutException as e:
                ultimo = f"{modelo} sin respuesta a tiempo ({type(e).__name__})"
                print(f"    Gemini {ultimo}", flush=True)
                if intento == 1:
                    break        # dos timeouts seguidos: probar otro modelo
                continue
            if r.status_code == 200:
                data = r.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                time.sleep(GEMINI_PAUSA_S)
                return parse_json_text("".join(p.get("text", "") for p in parts))
            texto = getattr(r, "text", "") or ""
            ultimo = f"{modelo} HTTP {r.status_code}: {texto[:300]}"
            print(f"    Gemini {ultimo}", flush=True)
            if r.status_code == 429 and ("PerDay" in texto or "limit: 0" in texto or "free_tier" in texto.lower() and "day" in texto.lower()):
                _agotados.add(modelo)   # sin cuota diaria: probar el siguiente modelo
                break
            if r.status_code in (400, 403, 404):
                if "API key" in texto or "PERMISSION_DENIED" in texto and "model" not in texto.lower():
                    raise RuntimeError(f"La key de Gemini fue rechazada: {texto[:200]}")
                _agotados.add(modelo)   # modelo no disponible para esta key
                break
            if r.status_code == 429:
                time.sleep(_espera_sugerida(texto, 30))
            else:  # 500/503: servidor saturado
                time.sleep(15 * (intento + 1))
    raise RuntimeError(f"Gemini no respondió con ningún modelo. Último error: {ultimo}")


def _anthropic(prompt: str, client=None) -> list[dict]:
    if client is None:
        import anthropic
        client = anthropic.Anthropic()
    msg = client.messages.create(
        model=ANTHROPIC_MODEL, max_tokens=16000, tools=[TOOL],
        tool_choice={"type": "tool", "name": TOOL["name"]},
        messages=[{"role": "user", "content": prompt}],
    )
    return parse_tool_response(msg.content)


def extract(pages: list[Page], proveedor: str, tarjetas: str, hoy: str, client=None, motor: str | None = None,
            secciones: list[str] | None = None, diag: dict | None = None) -> list[dict]:
    """Extrae beneficios de las páginas. Un bloque que falla no tira abajo a los demás; solo si
    fallan todos se levanta el error (para que el proveedor se reporte como caído)."""
    motor = motor or ("anthropic" if client is not None else backend())
    items: list[dict] = []
    errores: list[str] = []
    bloques = chunks(pages)
    for i, text in enumerate(bloques, 1):
        salida = SALIDA_TOOL if motor == "anthropic" else SALIDA_JSON
        prompt = PROMPT.format(hoy=hoy, proveedor=proveedor, tarjetas=tarjetas, paginas=text, salida=salida,
                               secciones=", ".join(secciones) if secciones else "las de comida y tiendas")
        try:
            items.extend(_anthropic(prompt, client) if motor == "anthropic" else _gemini(prompt, client))
        except Exception as e:  # noqa: BLE001
            errores.append(f"bloque {i}/{len(bloques)}: {type(e).__name__}: {e}"[:300])
            print(f"    {errores[-1]}", flush=True)
    if diag is not None:
        diag.update(bloques=len(bloques), bloques_fallidos=len(errores), errores_extractor=errores, extraidos_brutos=len(items))
    if bloques and len(errores) == len(bloques):
        raise RuntimeError("; ".join(errores)[:400])
    return items
