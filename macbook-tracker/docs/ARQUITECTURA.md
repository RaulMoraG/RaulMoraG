# Seguimiento de precios MacBook (Bélgica): auditoría y arquitectura

> Estado: **implementado** (fases 3-9). La sección 4 al final recoge los cambios respecto a la propuesta.

Documento de las fases 1 (auditoría) y 2 (propuesta). Fecha de la auditoría: 30/12/2026.

## 1. Auditoría del proyecto actual

### Qué existe hoy
| Pieza | Dónde vive | Responsabilidad |
|---|---|---|
| Tarea programada «Precios MacBook…» | Nube de Claude (no en el repo) | Planificador + orquestador + redactor del correo, todo en un **prompt de ~60 KB** |
| `macbook_scrape.py` v1 (329 líneas) | Copiado **dentro del prompt** | Lee Apple, Coolblue, MediaMarkt, Vanden Borre, Cash Converters, sondea Krefel/Fnac/Amazon/Bol |
| `amazon_check.py` (~40 líneas) | Copiado dentro del prompt | Lee fichas de Amazon (hoy desaconsejado) |
| `price-history.csv` | Google Drive, carpeta «tarea macbook» | Único almacenamiento histórico |
| `macbook_scrape.py` v2 (modular) | `macbook-tracker/` (sin commit) | Primer paso de modularización (conectores, robots.txt, registro) |
| Scripts sueltos de investigación | Directorio temporal de la sesión | `cc_scrape.py`, `diag_bs4.py`, `robots_check.py`: se pierden al cerrar la sesión |

### Problemas detectados
1. **El código no está versionado.** La versión desplegada vive dentro de un prompt; los scripts de trabajo, en una carpeta temporal. Solo `README.md` está en git.
2. **Responsabilidades mezcladas.** El agente de lenguaje redacta el correo, calcula variaciones y decide qué es «el mejor precio». Eso debe ser código determinista y con pruebas, no texto generado cada día.
3. **Duplicación.** `classify`, `ld`, `num`, `norm`, `cfg_ok`, `fail`, `avail`, `one`, `fetch/get` aparecen en 3–5 scripts. La lógica de robots.txt está copiada en dos sitios.
4. **Producto sin identidad.** La «configuración» es un texto libre (`MacBook Air M5 13" 16GB/512GB`, `MacBook Pro M5 14" 16GB/1TB (seg. mano)`): no hay identificador estable ni separación entre configuración y estado nuevo/usado.
5. **Datos sucios en el histórico.** Precios como texto con rangos (`1299-1429`, `1999-2329`), vacíos mezclados con «bloqueado», la tienda con la ciudad dentro (`Cash Converters (Bruxelles)`), el estado de la consulta mezclado con el pago a plazos, sin URL, sin disponibilidad, sin precio anterior.
6. **Histórico frágil.** Drive no permite editar un archivo: cada día se **crea uno nuevo y se tira el anterior a la papelera**. Un fallo a mitad de ejecución puede perder datos. No hay consultas (mínimo, máximo, media, 7/30 días).
7. **Sin pruebas.** Solo comprobaciones manuales.
8. **Registro de fallos inexistente** en la versión desplegada (v2 ya lo trae en JSONL).
9. **Dependencia de la sesión.** Ejecución, correo e histórico dependen de que un agente de lenguaje siga bien un prompt largo (ya hubo días en que omitió el aviso o copió mal datos).
10. **Cumplimiento.** La v1 desplegada usa un User-Agent de navegador, pide rutas que `robots.txt` prohíbe (búsqueda de Cash Converters, búsqueda de Bol.com) y lee fichas de Amazon. La v2 lo corrige.

### Qué sí funciona y se conserva
Apple, Coolblue, MediaMarkt y Cash Converters (categoría + fichas con stock real), el cálculo de verificación cruzada, el formato del correo aprobado y la carpeta de Drive como almacén accesible.

## 2. Arquitectura propuesta

```
macbook-tracker/
├── README.md                    cómo ejecutar y mantener
├── NOTAS_CONDICIONES.md         robots.txt + condiciones de uso por tienda (no sustituyen a la autorización)
├── config/
│   ├── products.toml            catálogo de productos y configuraciones a seguir
│   └── stores.toml              tiendas: estado, URLs semilla, modo (scraper / oficial / solo enlace)
├── tracker/
│   ├── models.py                ProductSpec, Observation (dataclasses)
│   ├── products.py              identificación y emparejado de configuraciones (config_id estable)
│   ├── net/ (http.py, robots.py) cliente con User-Agent honesto, robots.txt, pausas, circuito, registro
│   ├── parsing.py               JSON-LD, números, texto: utilidades compartidas
│   ├── scrapers/                un módulo por tienda: apple, coolblue, mediamarkt, cashconverters,
│   │                            vandenborre, krefel, official_feed (Fnac, Kieskeurig), link_only (Amazon, Bol.com)
│   ├── processing.py            limpieza, normalización y validación de observaciones
│   ├── storage.py               SQLite append-only + import/exportación CSV
│   ├── analysis.py              mínimo, máximo, media, variación diaria, 7/30 días, oportunidades
│   ├── report.py                informe: HTML (tablas) y Markdown (lista) desde los mismos datos
│   ├── mailer.py                envío SMTP por variables de entorno (sin credenciales en el código)
│   ├── pipeline.py              orquesta las 8 etapas
│   └── cli.py / __main__.py     python -m tracker run | report | stats
├── tests/                       unittest/pytest con HTML de ejemplo guardado (fixtures)
└── deploy/                      planificadores: tarea en la nube, cron, systemd, GitHub Actions
```

### Flujo diario (las 8 etapas pedidas)
1. Iniciar (run_id, hora de Bélgica) → 2. Consultar tiendas (cada scraper aislado) → 3. Recopilar `Observation` →
4. Validar/normalizar (precio numérico, configuración reconocida, descartar rangos) → 5. Guardar (solo `INSERT`) →
6. Comparar con el histórico (`analysis`) → 7. Generar informe (`report`) → 8. Enviar (`mailer`) o entregar el informe a la tarea programada.

### Identidad de producto
`config_id` = `{familia}-{pantalla}-{chip}-{ram}-{disco}`; por ejemplo `mba-13-m5-16-512` y `mbp-14-m6-16-1024`. La **condición** (nuevo / segunda mano), la **tienda** y la **variante** (color, teclado) son atributos de la oferta, no del producto. Así nunca se mezclan configuraciones y se pueden comparar series históricas.

### Base de datos (SQLite, solo se añaden filas)
- `runs(run_id, started_at, finished_at, trigger)`
- `products(config_id, family, screen_in, chip, ram_gb, storage_gb, generation, label)`
- `stores(store_id, name, mode, status_note)`
- `observations(id, run_id, observed_at, store_id, config_id, condition, variant, price_eur, previous_price_eur, availability, url, query_status, verified, note)` con **disparadores que impiden UPDATE y DELETE**
- `request_log(run_id, ts, store_id, url, http, outcome, reason)`
- Vistas: precio mínimo/máximo/medio por (config, condición, tienda), variación diaria, ventanas de 7 y 30 días.

### Persistencia en la nube
La ejecución en la nube es efímera. Se mantiene el histórico en Drive como `observations.csv` **que solo crece**; cada ejecución lo carga en SQLite, añade sus filas y vuelve a exportarlo. Con un servidor o ordenador propio basta con el archivo `.db`.

### Planificador
- **Principal (sin ordenador encendido):** la tarea programada de la nube, a las 08:00 de Bélgica. Se limita a ejecutar `python -m tracker run` y a entregar el informe **tal cual** (sin que el modelo reescriba precios).
- **Alternativas documentadas:** GitHub Actions (cron en UTC), cron/systemd en un servidor.

### Correo
Un único `Report` genera dos formatos: **HTML con tablas** (para envío SMTP) y **Markdown en lista** (para el correo de la tarea programada, donde las tablas no llegan). Nunca se muestran precios antiguos como actuales: una tienda sin lectura hoy sale como «sin lectura», con el motivo y el enlace.

### Tiendas (según tus decisiones)
| Tienda | Modo |
|---|---|
| Apple BE, Coolblue, MediaMarkt, Cash Converters | Scraper (páginas permitidas, User-Agent honesto, pausas) |
| Vanden Borre, Krefel | Scraper listo, **pendiente** hasta que respondan desde el entorno de ejecución |
| Fnac, Kieskeurig | Conector de fuente oficial (feed de afiliados/API) preparado; sin acceso, solo enlace |
| Amazon, Bol.com | Solo enlace |

### Fases y comprobación
Cada fase termina con las pruebas de las anteriores en verde (`python -m unittest`), y el sistema desplegado actual **no se toca** hasta la fase 8.

## 3. Decisiones tomadas por defecto (cámbialas si no te encajan)
- **Productos:** Air M5 13" 16/512 y Pro 14" **M6** 16/1 TB (el último chip que vende Apple) **y también** Pro 14" M5 16/1 TB (segunda mano y Bélgica). Tu texto pide «Pro M5» y «Pro M6»: se siguen ambos.
- **Hora:** 08:00 (Bélgica), en lugar de las 09:07 actuales.
- **Entrega del código a la tarea en la nube:** paquete único empaquetado en un solo archivo (`tools/bundle.py`) guardado en Drive; alternativa: añadir el repositorio como fuente de la tarea.

## 4. Arquitectura definitiva (cambios respecto a la propuesta)
- **SQLite es la base principal y persistente** (`TRACKER_DB`, por defecto `data/prices.db`). Ya NO se importa/exporta el histórico CSV en cada ejecución: Drive solo guarda copias (`tracker backup --out`); `import-csv/export-csv` son respaldo y migración.
- **Nuevo y segunda mano separados**: `condition` forma parte de la clave de serie (`tienda, config, condición, variante`), del análisis, del mejor precio, de las oportunidades y del informe (secciones Nuevos / Segunda mano). Cash Converters es siempre `segunda_mano`.
- **Catálogo verificable**: cada configuración tiene `status` (`verified`/`unverified`), `verified_on`, `availability_note`; solo las `verified` se consultan por defecto. Una configuración sin semilla en una tienda no se consulta allí (p. ej. Apple ya no vende el Pro M5 base).
- **Validaciones** (`processing.py`): rango plausible por configuración/condición, errores de extracción (no numérico, 0, rango, otra moneda), desviación frente a la mediana histórica (`suspicious`), título que contradice la configuración (descartado con motivo).
- **Informe** con sección de tiendas sin lectura y motivo, y gráfico de 30 días: SVG en HTML y sparklines `▁▂▃▄▅▆▇█` en Markdown; con menos de 2 días de histórico lo dice.
- **Reutilización**: `scrapers/jsonld_product.py` (ficha JSON-LD, base de Coolblue y Vanden Borre), `scrapers/offer_list.py` (listas de ofertas JSON-LD, base de MediaMarkt y Krefel), `net/offline.py` (fetcher de fixtures), `tools/bundle.py` (un solo archivo autoejecutable con la configuración embebida).
- **Observation**: `variant` = teclado (AZERTY) en tiendas nuevas, «Ciudad #artículo» en Cash Converters, ASIN en Amazon; el color va en el título/nota para que la serie no salte entre colores de igual precio.
