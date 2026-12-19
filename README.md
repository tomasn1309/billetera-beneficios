# Mi Billetera de Beneficios

Web personal con los beneficios de **comida y tiendas** de cinco proveedores: **Banco de Chile, Banco Falabella, Itaú, Copec Pay y Entel**. Se ordenan por día y por tarjeta, dicen cómo aprovecharlos (en el local, delivery, sitio web o app) y se ven en un mapa con **todas las sucursales de la Región Metropolitana**, agrupadas por centro comercial.

## Qué se sigue de cada sitio

| Proveedor | Secciones que importan |
|---|---|
| Banco de Chile | Sabores, Delivery, Marcas y cuotas |
| Banco Falabella | Restaurantes, Antojos |
| Itaú | Ruta gourmet |
| Copec Pay | Restaurante, Ruta Sabores |
| Entel | Comida, Tiendas |

Se define en `pipeline/sources.yaml`: URLs de inicio, secciones (se buscan por su nombre visible) y el catálogo de tarjetas de cada banco. Si un sitio cambia, se corrige ahí.

## Cómo funciona

```
GitHub Actions (lunes y día 1 de cada mes)  ->  python -m pipeline.run
  1. fetch.py     Playwright abre cada sitio, entra a cada sección (enlace o pestaña), expande "Ver más",
                  captura el texto y las respuestas JSON de fondo, y sigue las fichas de detalle
  2. extract.py   Gemini (gratis) o Claude lo convierte en beneficios: comercio, descuento, días, tarjetas,
                  modo de uso, cómo usarlo, direcciones. Solo comida y tiendas
  3. models.py    normaliza, descarta lo que no es comida ni tiendas y calcula qué tarjetas califican
  4. merge.py     altas, cambios, ausencias, bajas y vencidos, con resguardos
  5. geocode.py   OpenStreetMap: todas las sucursales de cada comercio en la RM y su centro comercial
  6. data/        beneficios.json, sucursales.json, cambios/, estado.json y diagnostico/
Después se publica la web (GitHub Pages).
```

## Cómo saber si va bien o mal

1. **Actions → Actualizar beneficios**: abre la última corrida; el resumen muestra ✅ o ⚠️ por proveedor.
2. **`data/ALERTA.txt`**: si existe, un proveedor lleva 2 o más corridas fallidas.
3. **`data/diagnostico/<proveedor>.json`**: qué páginas abrió, qué secciones encontró, cuántos beneficios extrajo y cuántos descartó. Es lo primero que se mira cuando algo falla.
4. **`data/cambios/AAAA-MM-DD.md`**: qué entró, qué salió y qué cambió.

## Reglas de altas y bajas

| Situación | Qué pasa |
|---|---|
| Aparece un beneficio nuevo | Se agrega con la etiqueta **Nuevo** por 10 días |
| Vuelve a aparecer | Se actualiza y queda verificado hoy |
| No aparece en una corrida | Suma una ausencia y la web dice “Confirma en la app” |
| No aparece en 2 corridas sanas seguidas | Se da de baja (`data/retirados.json`) |
| Su `vigencia_hasta` ya pasó | Se da de baja de inmediato |
| Una sección del sitio no abrió | Lo que venía de ella **no** suma ausencias |
| Un sitio falla o trae menos del 40% de lo anterior | No se toca nada de ese proveedor |
| Cambias `sources.yaml` (otro banco, otra categoría) | Lo que ya no corresponde se da de baja al instante |
| Está en `data/manual.json` | Nunca se da de baja por ausencia |

## Mis tarjetas

En la web, **Mis tarjetas** guarda (solo en tu navegador) qué tarjeta tienes en cada banco. Un beneficio que exige otra tarjeta se oculta; si no marcas ninguna, se muestra todo. El catálogo de tarjetas y sus palabras clave están en `sources.yaml`: ajusta los nombres si no coinciden con los tuyos.

## Puesta en marcha (gratis)

1. **Key de Gemini** (gratis, sin tarjeta): [aistudio.google.com/apikey](https://aistudio.google.com/apikey) → *Create API key*.
2. **Secretos** en *Settings → Secrets and variables → Actions*: `GEMINI_API_KEY` y, para Google Maps, `GOOGLE_MAPS_KEY` (Maps JavaScript API, restringida a `https://TU_USUARIO.github.io/*`). Sin esta última el mapa usa OpenStreetMap.
3. **Pages**: *Settings → Pages → Source: GitHub Actions*.
4. **Actions → Actualizar beneficios → Run workflow**.

## Desarrollo local

```bash
pip install -r requirements.txt && python -m playwright install chromium
python -m pytest -q
GEMINI_API_KEY=... python -m pipeline.run --solo itau --dry-run   # prueba un proveedor sin escribir
python -m pipeline.run --solo-ubicar                              # solo sucursales y centros comerciales
GOOGLE_MAPS_KEY=... python scripts/build_site.py && python -m http.server -d _site 8000
```

Mapas: Google Maps si hay key; si no, Leaflet + OpenStreetMap, con agrupación de puntos. Los datos de beneficios son de sitios públicos y pueden cambiar: confirma siempre las condiciones en la app del banco antes de pagar.
