# Notas de condiciones de acceso por tienda

Fecha de las comprobaciones: 29-30/12/2026, desde el entorno de ejecución actual (red con proxy). Resumen honesto de lo que se pudo leer y de lo que NO. **robots.txt NO es una autorización, y la ausencia de una cláusula tampoco lo es**: es solo el mínimo técnico que se respeta. No se ha pedido permiso expreso a ninguna tienda. Uso personal, bajo volumen (pausa mínima de 1,5 s por sitio), User-Agent honesto `MacBookPriceTracker/1.0 (uso personal, bajo volumen, no comercial)`, sin evasión de protecciones.

Si una tienda lo solicita o cambia sus condiciones, se desactiva en `config/stores.toml` (`enabled = false`).

| Tienda | Modo | robots.txt y condiciones (lo que se pudo leer) |
|---|---|---|
| Apple Store BE | Scraper | robots.txt legible: no prohíbe las rutas `/be-fr/shop/buy-mac/...` que se leen. Las condiciones de uso prohíben copiar/reproducir contenido sin permiso: se leen solo precios de uso personal, sin reproducir contenido. |
| Coolblue | Scraper | robots.txt legible: las rutas de fichas y de categoría de portátiles no están prohibidas; sus `Crawl-delay` (20 s y 2 s) aparecen solo para otros robots con nombre propio, no para `*`. Las condiciones prohíben copiar/reproducir contenido sin permiso. |
| MediaMarkt | Scraper | robots.txt legible y permisivo para las rutas usadas. Texto legal insuficiente para concluir nada más: queda como riesgo aceptado por el usuario. En una ejecución anterior respondió 403 con reto anti-bot: en ese caso el sitio se corta (sin reintentos) y se informa. |
| Cash Converters BE | Scraper (segunda mano) | Su robots.txt (PrestaShop) prohíbe su buscador interno (`controller=search`, `?search_query=`, `?order=`...): **no se usa**; solo la categoría `https://www.cashconverters.be/fr/135-ordinateurs-portables?page=N` y las fichas. Sus condiciones limitan la reproducción a uso personal y privado. La lista incluye artículos agotados: el stock real se lee en la ficha (JSON-LD `offers.availability`). |
| Vanden Borre | Conector listo, PENDIENTE | Desde el entorno actual dio error de red/500 y su robots.txt no se pudo leer: no se pide nada (solo se intenta `robots.txt`). Se activará solo cuando robots.txt sea legible y permita las rutas. |
| Krefel | Conector listo, PENDIENTE | Su CDN respondió HTTP 500 (página de mantenimiento) incluso para robots.txt: no se pide nada. |
| Fnac BE | Fuente oficial (feed CSV) | Protegida con DataDome (reto JS): sin acceso automatizado. Solo enlace hasta disponer de un feed de afiliados (`FNAC_FEED_PATH`). |
| Kieskeurig | Fuente oficial (feed CSV) | Reto JS: sin acceso automatizado. Solo enlace hasta disponer de un feed (`KIESKEURIG_FEED_PATH`). |
| Amazon.fr | Solo enlace | Reto AWS WAF; las fichas solo responden a un navegador. Decisión del usuario: solo enlaces, cero peticiones. (Programa de afiliados/PA-API si se quiere precio.) |
| Bol.com | Solo enlace | Respondió 403 y su robots.txt prohíbe `/*/s/` (búsquedas). Decisión del usuario: solo enlaces, cero peticiones. |

## Qué NO se hace nunca
Rotar proxies, resolver CAPTCHA, manipular cookies de protección, usar navegadores automatizados (Playwright/Selenium), enviar cabeceras falsas o suplantar un navegador, reintentar tras un reto anti-bot, pedir rutas prohibidas por robots.txt o pedir nada si robots.txt no se puede leer.

## Qué NO se pudo verificar
Las condiciones de uso completas de MediaMarkt, Vanden Borre, Krefel, Fnac, Kieskeurig y Bol.com (páginas legales inaccesibles o insuficientes desde este entorno). No se ha consultado a las tiendas sobre autorización de acceso automatizado.
