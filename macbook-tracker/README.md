# Seguimiento de precios de MacBook (Bélgica)

Sistema modular que, cada día, consulta tiendas belgas, valida los precios, los guarda en SQLite, los compara con el histórico y genera un informe (HTML con tablas y gráfico SVG; Markdown en lista para correos de tareas programadas). Uso personal y no comercial.

Seguimos tres configuraciones, cada una con su `config_id` estable: `mba-13-m5-16-512` (Air 13" M5 16/512), `mbp-14-m6-16-1024` (Pro 14" M6 16/1 TB) y `mbp-14-m5-16-1024` (Pro 14" M5 16/1 TB). Nuevo y segunda mano se tratan SIEMPRE por separado.

## Requisitos e instalación
- Python 3.13 (biblioteca estándar; `tomllib`) y `curl`. No hay dependencias externas (`pytest` solo si quieres ejecutar las pruebas con pytest).
- `git clone` y listo: no hay `pip install`. Copia `.env.example` a `.env` y rellena el SMTP si quieres recibir el correo.

## Uso
```bash
python -m tracker run                    # ejecución completa: consulta, guarda, compara, informe y envío
python -m tracker run --no-mail          # igual, pero solo guarda el informe en out/informe-AAAA-MM-DD.{html,md}
python -m tracker run --only apple,coolblue --dry-run   # prueba sin guardar ni enviar (imprime el informe)
python -m tracker run --fixtures tests/fixtures/manifest.json --dry-run   # SIN red, con HTML guardado
python -m tracker report [--run-id ID] [--format md|html|both] [--save]   # regenera el informe desde la base
python -m tracker stats --config mba-13-m5-16-512                         # mín/máx/media y 7/30 días por serie
python -m tracker catalog                                                  # configuraciones y su verificación
python -m tracker migrate-legacy price-history.csv                         # histórico antiguo de Drive
python -m tracker backup --out copias/   # copia .db + observations.csv (para Drive); --out x.db o x.csv también
python -m tracker export-csv obs.csv | import-csv obs.csv                  # respaldo/migración (idempotente)
```
Códigos de salida: `0` correcto · `1` error · `2` ningún precio verificado · `3` correo no enviado (informe guardado) · `64` uso incorrecto. Los logs van a stderr (`-v` para detalle).

## Configuración
| Archivo | Contenido |
|---|---|
| `config/products.toml` | Catálogo: familia, pantalla, chip, RAM, disco, `status` (`verified`/`unverified`), `verified_on`, `availability_note`, rangos plausibles |
| `config/stores.toml` | Ajustes (`time_budget_s`, `min_delay_s`, `db_path`), y por tienda: modo (`scraper`, `official_feed`, `link_only`), `pending`, URLs semilla por configuración (`products`, `listings`, `links`) y opciones |

Variables de entorno (ninguna credencial en el código; ver `.env.example`):
`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_STARTTLS`, `MAIL_FROM`, `MAIL_TO` (varios destinatarios separados por comas) · `TRACKER_DB` (ruta de la base) · `TRACKER_BUDGET_S` · `TRACKER_CONFIG_DIR` · `FNAC_FEED_PATH`, `KIESKEURIG_FEED_PATH` (feeds CSV oficiales). Sin `SMTP_HOST`/`MAIL_TO` el pipeline NO falla: guarda el informe en `out/` y termina con código 3.

## Arquitectura (resumen; detalle en `docs/ARQUITECTURA.md`)
`tracker/models.py` (ProductSpec, Observation) · `products.py` (config_id y emparejado que no mezcla configuraciones) · `parsing.py` (JSON-LD, números, disponibilidad) · `net/` (cliente HTTP con robots.txt, pausas, circuito y registro; analizador de robots) · `scrapers/` (un módulo por tienda sobre la clase base `Scraper`) · `processing.py` (validación) · `storage.py` (SQLite inmutable) · `analysis.py` · `report.py` · `mailer.py` · `pipeline.py` (8 etapas) · `cli.py`.

Flujo diario: iniciar → consultar tiendas (cada una aislada) → recopilar → validar/normalizar → guardar → comparar → informe → enviar/entregar.

### Validaciones (processing.py)
Se degradan a «sin lectura» (precio NULL, no verificado) los precios no numéricos, cero, negativos, en otra moneda o fuera del rango plausible de la configuración y condición. Se descartan (y se registra el motivo) las lecturas cuyo título contradice la configuración buscada (pantalla, chip, RAM, disco, generación) o que declaran segunda mano siendo «nuevo». Un precio verificado que se desvía más de un 35 % por debajo o un 50 % por encima de la mediana histórica (mínimo 3 datos) se marca `suspicious`: no cuenta como mejor precio ni oportunidad y se avisa en el informe. Los scrapers añaden autochequeos propios (JSON-LD = importe visible en Coolblue; ficha = bootstrap en Apple; ficha propia = variante en MediaMarkt).

## Almacenamiento histórico (SQLite es la base principal)
Un archivo `.db` persistente (por defecto `data/prices.db`, `TRACKER_DB` o `--db`). Tablas `runs`, `products`, `stores`, `observations`, `request_log`. `observations` es inmutable (disparadores abortan UPDATE y DELETE); cada fila guarda hora UTC y de Bélgica, tienda, config, condición, variante, precio (NULL si no hay lectura), `previous_price_eur` (último verificado anterior, calculado al insertar), disponibilidad, URL, estado, verificado y nota. Clave natural única: `run_id + tienda + config + condición + variante`.

**Darle almacenamiento persistente** (el histórico NO se importa/exporta entero en cada ejecución):
- Servidor/ordenador propio: la ruta de `TRACKER_DB` en un disco normal o volumen (`deploy/cron.example`, `deploy/systemd/`).
- GitHub Actions: la base vive en la rama `data` (`deploy/github-actions-daily.yml`; no probado). Las cachés de Actions caducan: no son fiables.
- Tarea programada en la nube sin disco persistente: la base viaja a Drive como **copias versionadas** `prices-<UTC>-n<filas>.db` (nunca se sobrescribe ni se borra nada). Cada sesión restaura la mejor copia válida, ejecuta y sube una copia nueva; ver `deploy/scheduled-task-prompt.md`.
  - Transporte comprobado: subir con `create_file` y `base64Content="sha256:<hash>:<ruta>"` y bajar con `download_file_content` (guarda en disco) mueven el archivo **sin que pase por el modelo**, con hash idéntico.
  - Seguridad ante fallos: `db-check` (integridad, esquema, filas) descarta copias corruptas o truncadas; `db-check --min-rows` impide subir una copia más pobre que la restaurada; si hay copias pero ninguna es válida, la tarea PARA en vez de crear una base vacía.
  - Guardado atómico (`save_run`: ejecución, observaciones y registro de peticiones en una sola transacción) y `--once-per-day`: repetir la tarea el mismo día reutiliza la ejecución de hoy (0 peticiones, 0 filas nuevas).
  - Dos copias divergentes se unen sin duplicar con `merge-db`.
- Respaldo y migración: `backup --out`, `export-csv`, `import-csv` (idempotente: importar dos veces no duplica) y `migrate-legacy` (solo migra como precio los valores numéricos con verificado=sí; rangos, vacíos y no verificados quedan como «migración sin precio»).

## Planificación diaria (08:00 hora de Bélgica)
- Tarea programada de Claude: `deploy/scheduled-task-prompt.md` (ejecuta y reenvía el `.md` tal cual) con `tools/bundle.py` para entregar el código en un solo archivo (`python tools/bundle.py` → `dist/tracker_bundle.py`; la versión publicada para la tarea en la nube es `release/tracker_bundle.py`, fijada por commit y hash en el texto de la tarea).
- `deploy/github-actions-daily.yml`: cron a las 06:00 y 07:00 UTC; solo actúa la que cae a las 08:00 locales (verano e invierno).
- `deploy/cron.example` (`CRON_TZ=Europe/Brussels`) y `deploy/systemd/macbook-tracker.{service,timer}` (`OnCalendar=*-*-* 08:00:00 Europe/Brussels`).

## Tiendas
Ver `NOTAS_CONDICIONES.md`. Resumen: scraper (Apple, Coolblue, MediaMarkt, Cash Converters = segunda mano); conectores listos pero pendientes (Vanden Borre, Krefel); fuente oficial por feed CSV (Fnac, Kieskeurig); solo enlace, cero peticiones (Amazon, Bol.com).

## Cómo añadir
- **Un producto**: añade un bloque `[[products]]` en `config/products.toml` con `status = "unverified"`, comprueba en una fuente real que la configuración existe (RAM/disco/pantalla/chip), anota `verified_on` y `availability_note`, añade URLs semilla en `config/stores.toml` y pásalo a `verified`. La prueba `CatalogEvidenceTests` exige que toda configuración `verified` aparezca en alguna fixture real. NO inventes configuraciones.
- **Una tienda**: crea `tracker/scrapers/<tienda>.py` con una subclase de `Scraper` (o de `ListingProductScraper`/`OfferListScraper` si lee JSON-LD), regístrala en `scrapers/registry.py`, añade `[stores.<clave>]` en `stores.toml`, guarda HTML real en `tests/fixtures/real/` (gzip) y añádelo al manifiesto. Antes: lee robots.txt y las condiciones de uso y documéntalo en `NOTAS_CONDICIONES.md`. NO se admite evasión de protecciones.

## Pruebas
```bash
python -m unittest discover -s tests -v     # (también: python -m pytest tests)
```
Las pruebas no usan red: sirven HTML real guardado (`tests/fixtures/`, ver su README; algunas páginas mínimas son sintéticas y se indican como tales).

## Mantenimiento
- Un scraper deja de leer una tienda: mira `request_log` en la base (`SELECT * FROM request_log WHERE outcome != 'ok'`) y el informe (sección F). Guarda el HTML nuevo como fixture antes de tocar el parser.
- Retos anti-bot, 403/429, mantenimiento o corte de red: el sitio se corta en esa ejecución, sin reintentos; no se añade ninguna evasión.
- Tras cambiar el paquete, regenera el bundle (`python tools/bundle.py`) y vuelve a subirlo.

## Correo: SVG, PNG y prueba real de SMTP
- El archivo `out/informe-AAAA-MM-DD.html` lleva los gráficos como **SVG en línea** (se ve en un navegador). Gmail y Outlook **no muestran SVG en línea**, así que el correo que sale por SMTP usa el mismo gráfico como **PNG incrustado** (`cid:`, multipart/related), generado con la biblioteca estándar (`tracker/pngchart.py`).
- Probar el SMTP real una vez (credenciales solo en variables de entorno, nunca en el código):
  `SMTP_HOST=smtp.gmail.com SMTP_PORT=587 SMTP_USER=tu@gmail.com SMTP_PASSWORD=<contraseña de aplicación> MAIL_TO=tu@gmail.com python -m tracker mail-test`
  Llega un correo con una tabla, un enlace y un gráfico PNG. En Gmail hace falta verificación en dos pasos y una «contraseña de aplicación».
