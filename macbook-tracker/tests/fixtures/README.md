# Fixtures de las pruebas

- `real/*.gz`: HTML y robots.txt REALES guardados de las tiendas el 29-30/12/2026 (comprimidos con gzip).
- `synthetic/`: páginas MÍNIMAS reconstruidas a mano porque no se guardó la captura real; se basan en los datos reales
  indicados en el encargo y NO son capturas:
  - `apple_pro_sub.html` (ficha del Pro M6 16/1 TB, 2329 €), `cb_pro_m5_971049.html` (Coolblue Pro M5, 2019 €),
  - `mm_air_starlight_2222811.html` (MediaMarkt Air Starlight, 1299 €),
  - `cc_1321819.html` (Evere 1099,99 €), `cc_1311937.html` (Etterbeek QWERTY 1499,99 €), `cc_1308229.html` (Antwerpen 1599,99 €),
  - `cc_cat_p3.html` (página 3 de la categoría con esos tres artículos).
- `manifest.json`: URL -> archivo, para el fetcher sin red (`tracker.net.offline.ManifestFetcher`).
- `legacy_history_sample.csv`: ejemplo del histórico antiguo (formato de Drive).
