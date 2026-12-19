"""Descarga las páginas de beneficios con un navegador real (Playwright).

Los cinco sitios arman su contenido con JavaScript, así que aquí no se lee el HTML crudo:
1. Se abre la página de inicio de cada proveedor.
2. Para cada sección de interés (p. ej. "Sabores", "Ruta gourmet") se busca por su nombre visible un
   enlace o una pestaña, se entra y se guarda el texto ya renderizado.
3. Además se guardan las respuestas JSON que la página pidió por detrás (a veces traen más datos
   que el texto: direcciones, vigencias, tarjetas).
4. Se siguen las fichas de detalle de cada beneficio (límite configurable).
Todo queda descrito en un diagnóstico que se publica en data/diagnostico/ para saber qué pasó.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from .models import norm

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/129.0 Safari/537.36")
RASTREADORES = ("google-analytics", "googletagmanager", "doubleclick", "facebook", "hotjar", "clarity.ms", "newrelic",
                "segment.", "onetrust", "cookielaw", "sentry", "datadog", "adobedtm", "tiktok", "linkedin", "criteo",
                "taboola", "optimizely", "contentsquare", "googleapis.com/maps", "gstatic", "bat.bing", "snapchat",
                "tealium", "clevertap", "braze", "branch.io", "appsflyer", "amplitude", "mixpanel", "fullstory")


@dataclass
class Page:
    url: str
    ok: bool
    text: str = ""
    links: list[str] = field(default_factory=list)
    error: str | None = None
    seccion: str | None = None
    tipo: str = "html"        # html | json (respuesta de fondo de la página)


def limpiar(texto: str) -> str:
    """Quita líneas vacías y repetidas (menús, pies de página) para gastar menos en el extractor."""
    vistas, out = set(), []
    for linea in texto.splitlines():
        l = linea.strip()
        if not l:
            continue
        if len(l) < 40:
            if l in vistas:
                continue
            vistas.add(l)
        out.append(l)
    return "\n".join(out)


class Visita:
    """Una pestaña del navegador, con captura de las respuestas JSON que pide la página."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.page = None
        self._json: dict[str, str] = {}
        self._tareas: list[asyncio.Future] = []

    async def _guardar(self, resp) -> None:
        try:
            url = resp.url
            if resp.status != 200 or any(r in url for r in RASTREADORES):
                return
            if "json" not in (resp.headers.get("content-type") or "").lower():
                return
            cuerpo = await resp.text()
            if 400 <= len(cuerpo) <= 800_000:
                self._json.setdefault(url, cuerpo)
        except Exception:  # noqa: BLE001 — respuestas que se cierran, redirecciones, etc.
            pass

    def _on_response(self, resp) -> None:
        self._tareas.append(asyncio.ensure_future(self._guardar(resp)))

    async def abrir(self, url: str, timeout_ms: int = 45000) -> str | None:
        """Abre la URL. Devuelve None si resultó, o el motivo del error."""
        if self.page:
            await self.page.close()
        self.page = await self.ctx.new_page()
        self.page.on("response", self._on_response)
        try:
            resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception as e:  # noqa: BLE001
            return f"{type(e).__name__}: {e}"[:300]
        if resp is not None and resp.status >= 400:
            return f"HTTP {resp.status}"
        await self._esperar()
        return None

    async def _esperar(self) -> None:
        try:
            await self.page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:  # noqa: BLE001
            pass
        await self.page.wait_for_timeout(1200)

    async def _expandir(self) -> None:
        p = self.page
        for _ in range(8):  # gatilla carga diferida
            await p.mouse.wheel(0, 4000)
            await p.wait_for_timeout(500)
        for label in ("Ver m[aá]s", "Cargar m[aá]s", "Mostrar m[aá]s", "Ver todos", "Ver m.s"):
            for _ in range(6):
                btn = p.get_by_role("button", name=re.compile(label, re.I))
                if await btn.count() == 0:
                    btn = p.get_by_role("link", name=re.compile(rf"^\s*{label}\s*$", re.I))
                    if await btn.count() == 0:
                        break
                try:
                    await btn.first.click(timeout=2500)
                    await p.wait_for_timeout(900)
                except Exception:  # noqa: BLE001
                    break

    async def instantanea(self, seccion: str | None) -> list[Page]:
        """Texto renderizado de la página actual + JSON de fondo capturado desde la última instantánea."""
        await self._expandir()
        await asyncio.gather(*self._tareas, return_exceptions=True)
        self._tareas.clear()
        url = self.page.url
        texto = await self.page.inner_text("body")
        hrefs = await self.page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        out = [Page(url, True, text=limpiar(texto), links=sorted(set(hrefs)), seccion=seccion)]
        for u, cuerpo in sorted(self._json.items(), key=lambda kv: -len(kv[1]))[:6]:
            out.append(Page(u, True, text=cuerpo[:60000], seccion=seccion, tipo="json"))
        self._json.clear()
        return out

    async def enlaces(self) -> list[dict]:
        return await self.page.eval_on_selector_all(
            "a[href]", "els => els.map(e => ({t: (e.innerText || e.getAttribute('aria-label') || '').trim(), h: e.href}))")

    async def pulsar(self, etiqueta: str) -> bool:
        """Pulsa una pestaña, botón o enlace con ese texto exacto. True si pudo."""
        rx = re.compile(rf"^\s*{re.escape(etiqueta)}\s*$", re.I)
        candidatos = [self.page.get_by_role("tab", name=rx), self.page.get_by_role("button", name=rx),
                      self.page.get_by_role("link", name=rx), self.page.get_by_text(rx)]
        for loc in candidatos:
            try:
                if await loc.count() == 0:
                    continue
                await loc.first.scroll_into_view_if_needed(timeout=3000)
                await loc.first.click(timeout=4000)
                await self._esperar()
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def cerrar(self) -> None:
        if self.page:
            await self.page.close()


def buscar_enlace(enlaces: list[dict], etiqueta: str, base: str) -> str | None:
    """Enlace cuyo texto visible es la etiqueta (o empieza con ella), dentro del mismo sitio."""
    e = norm(etiqueta)
    host = urlparse(base).netloc
    mejor = None
    for a in enlaces:
        t = norm(a.get("t", "").split("\n")[0])
        h = (a.get("h") or "").split("#")[0]
        if not h or h.startswith("javascript") or urlparse(h).netloc != host:
            continue
        if t == e:
            return h
        if mejor is None and t.startswith(e) and len(t) <= len(e) + 25:
            mejor = h
    return mejor


async def fetch_provider(src: dict, cfg: dict) -> tuple[list[Page], dict]:
    from playwright.async_api import async_playwright

    t_fin = time.monotonic() + cfg.get("presupuesto_s", 420)
    diag: dict = {"paginas": [], "secciones": {}, "avisos": []}
    pages: list[Page] = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        ctx = await browser.new_context(
            user_agent=UA, locale="es-CL", timezone_id="America/Santiago", viewport={"width": 1366, "height": 900},
            extra_http_headers={"Accept-Language": "es-CL,es;q=0.9,en;q=0.6"})
        await ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")

        async def liviano(route):  # sin imágenes ni fuentes: carga más rápido y con menos timeouts
            if route.request.resource_type in ("image", "font", "media"):
                await route.abort()
            else:
                await route.continue_()
        await ctx.route("**/*", liviano)

        v = Visita(ctx)
        secciones = src.get("secciones") or []
        hub = src["inicio"][0]
        hub_ok = False
        for u in src["inicio"]:
            err = await v.abrir(u)
            if err:
                pages.append(Page(u, False, error=err))
                continue
            hub_ok = True
            hub = u
            snap = await v.instantanea(None)
            pages.extend(snap)
            if not secciones:
                break

            for s in secciones:
                nombre, url_directa = s["nombre"], s.get("url")
                if time.monotonic() > t_fin:
                    diag["secciones"][nombre] = "sin tiempo"
                    continue
                como = None
                if url_directa:
                    err = await v.abrir(url_directa)
                    if err is None:
                        como = "url"
                    else:
                        diag["avisos"].append(f"{nombre}: la URL directa falló ({err}); se busca por nombre")
                if como is None:
                    if (v.page is None) or v.page.url.split("#")[0].rstrip("/") != u.split("#")[0].rstrip("/"):
                        if await v.abrir(u):
                            diag["secciones"][nombre] = "no se pudo reabrir el inicio"
                            continue
                    href = buscar_enlace(await v.enlaces(), nombre, u)
                    if href and href.rstrip("/") != v.page.url.split("#")[0].rstrip("/"):
                        if await v.abrir(href) is None:
                            como = "enlace"
                    if como is None and await v.pulsar(nombre):
                        como = "pestaña"
                if como is None:
                    diag["secciones"][nombre] = "no encontrada"
                    continue
                snap = await v.instantanea(nombre)
                diag["secciones"][nombre] = f"{como}: {len(snap[0].text)} caracteres, {len(snap) - 1} respuestas JSON"
                pages.extend(snap)
        if not hub_ok and not any(p.ok for p in pages):
            await v.cerrar()
            await browser.close()
            diag["paginas"] = _resumen(pages)
            return pages, diag

        # si ninguna sección se encontró, el extractor recibe la página general y filtra por su cuenta
        hay_seccion = any(p.seccion for p in pages if p.ok)
        if secciones and not hay_seccion:
            diag["avisos"].append("ninguna sección encontrada: se usa la página general")

        # fichas de detalle
        seguir = src.get("seguir")
        if seguir and cfg.get("max_detalle", 0) > 0:
            hosts = {urlparse(x).netloc for x in src["inicio"]}
            vistos = {p.url for p in pages}
            pendientes: list[tuple[str, str | None]] = []
            for p in pages:
                if p.tipo != "html" or not p.ok:
                    continue
                for h in p.links:
                    h = urljoin(p.url, h).split("#")[0]
                    if urlparse(h).netloc in hosts and seguir in h and h not in vistos and h.rstrip("/") != p.url.rstrip("/"):
                        vistos.add(h)
                        pendientes.append((h, p.seccion))
            pendientes = pendientes[: cfg["max_detalle"]]
            sem = asyncio.Semaphore(3)

            async def una(u: str, sec: str | None) -> list[Page]:
                async with sem:
                    if time.monotonic() > t_fin:
                        return []
                    w = Visita(ctx)
                    try:
                        err = await w.abrir(u, 30000)
                        if err:
                            return [Page(u, False, error=err, seccion=sec)]
                        snap = await w.instantanea(sec)
                        snap[0].text = snap[0].text[:5000]
                        return snap[:1]       # de las fichas solo importa el texto
                    except Exception as e:  # noqa: BLE001
                        return [Page(u, False, error=f"{type(e).__name__}: {e}"[:200], seccion=sec)]
                    finally:
                        await w.cerrar()

            for lote in await asyncio.gather(*(una(u, s) for u, s in pendientes)):
                pages.extend(lote)
            diag["fichas_de_detalle"] = len(pendientes)

        await v.cerrar()
        await browser.close()
    if hay_seccion:  # la página general mezcla todas las categorías: solo sirvió para encontrar enlaces
        pages = [p for p in pages if p.seccion or not p.ok]
    diag["paginas"] = _resumen(pages)
    diag["muestra"] = next((p.text[:700] for p in pages if p.ok and p.tipo == "html" and p.seccion), "")
    return pages, diag


def _resumen(pages: list[Page]) -> list[dict]:
    return [{"url": p.url[:140], "ok": p.ok, "tipo": p.tipo, "seccion": p.seccion, "caracteres": len(p.text),
             **({"error": p.error} if p.error else {})} for p in pages]
