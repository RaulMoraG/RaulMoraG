# Texto para la tarea programada de Claude (nube, a las 08:00 de Bélgica)

Es **procedimiento, no redacción**: el modelo no calcula ni escribe precios. Ejecuta, guarda y reenvía el informe tal cual.
Sustituye los cuatro marcadores `{{...}}` al desplegar (ver «Cómo desplegar una versión nueva» al final).

Cómo funciona la persistencia en una sesión efímera (comprobado, ver README «Persistencia»):
- **Subir** a Drive: `create_file` con `base64Content` = `sha256:<hash>:<ruta absoluta>` (el archivo viaja sin pasar por el modelo).
- **Bajar** de Drive: `download_file_content` guarda el archivo en disco y devuelve su ruta (tampoco pasa por el modelo).
- La base es una **copia versionada**: `prices-<UTC>-n<filas>.db`. Nunca se sobrescribe ni se borra nada; si una sesión muere a medias, Drive conserva la copia anterior.

```
Ejecuta el seguimiento de precios de MacBook (Bélgica) y reenvíame el informe SIN modificarlo.
Reglas: no inventes ni corrijas precios; no uses datos antiguos como actuales; no intentes saltarte captchas ni protecciones;
no compres nada ni introduzcas datos personales. Usa Bash con timeout 480000 en el paso 3.

1. PREPARAR. Trabaja SIEMPRE en /home/user/work (no en ~ ni /root: Drive rechaza subir archivos por referencia fuera de /home/user).
   mkdir -p /home/user/work && cd /home/user/work. Descarga el programa y COMPRUEBA SU HUELLA antes de ejecutarlo:
     curl -fsSL -o tracker_bundle.py https://raw.githubusercontent.com/RaulMoraG/RaulMoraG/{{COMMIT}}/macbook-tracker/release/tracker_bundle.py
     echo "{{BUNDLE_SHA256}}  tracker_bundle.py" | sha256sum -c -
   Si la huella no coincide o la descarga falla: NO ejecutes nada; avísame del error y termina.

2. RESTAURAR EL HISTÓRICO (SQLite) DESDE DRIVE. Carpeta de datos, id {{DATA_FOLDER_ID}}.
   a) Con search_files busca  parentId = '{{DATA_FOLDER_ID}}' and title contains 'prices-' and trashed = false  (excluye snippets) y
      pasa los títulos a:  python3 tracker_bundle.py generation-order "<título1>" "<título2>" ...   (imprime el mejor candidato primero).
   b) Para cada candidato, por orden: download_file_content (te dará una ruta local), cópialo a /home/user/work/prices.db y ejecuta
        python3 tracker_bundle.py db-check /home/user/work/prices.db
      Quédate con el primero cuyo resultado sea "ok": true y apunta ROWS_BEFORE = su campo "rows".
   c) Si hay copias pero NINGUNA pasa db-check: PARA. No crees una base nueva (se perdería el histórico a la vista);
      avísame con el detalle y termina. Si no hay NINGUNA copia (primera vez): empieza con base nueva y ROWS_BEFORE = 0.

3. EJECUTAR (consulta las tiendas permitidas, guarda, compara y genera el informe; sin correo propio):
     cd /home/user/work && python3 tracker_bundle.py run --no-mail --once-per-day --trigger scheduled-task --db prices.db --out-dir out
   Código 0 = correcto. 2 = ninguna tienda dio precio verificado (continúa: se guarda y se informa igualmente).
   Cualquier otro código = error: NO subas la base; avísame con el código y las últimas líneas del log, y reenvía el informe si existe.
   Si imprime "REUTILIZADA", ya había una ejecución de hoy: no se añadió ninguna fila (es normal si alguien la lanzó antes).

4. GUARDAR LA BASE EN DRIVE (solo si tiene filas nuevas):
     python3 tracker_bundle.py db-check /home/user/work/prices.db --min-rows ROWS_BEFORE
   Si falla, NO subas nada. Si "rows" es igual a ROWS_BEFORE no hay nada nuevo: salta a 5.
   Si hay filas nuevas: NOMBRE=$(python3 tracker_bundle.py generation-name /home/user/work/prices.db) ; HASH=$(sha256sum /home/user/work/prices.db | cut -d' ' -f1)
   create_file(title=NOMBRE, parentId={{DATA_FOLDER_ID}}, contentMimeType=application/octet-stream, disableConversionToGoogleType=true,
               base64Content="sha256:$HASH:/home/user/work/prices.db").
   Comprueba que el fileSize devuelto es igual al de `stat -c %s prices.db`; si no, vuelve a subirlo una vez. No borres copias antiguas.

5. ENTREGAR EL INFORME. El informe de hoy está en /home/user/work/out/informe-AAAA-MM-DD.md (y .html).
   a) Respaldo en Drive, carpeta {{REPORTS_FOLDER_ID}}: calcula el hash REAL de cada archivo (sha256sum) y súbelos con la misma referencia a archivo
      (`sha256:<hash real>:/home/user/work/out/informe-AAAA-MM-DD.md` y `.html`). Nunca uses un hash de relleno. Si ya existe en esa carpeta un archivo con
      el mismo título (repetición del mismo día), NO lo subas otra vez.
   b) Envíamelo con PushNotification: el texto del archivo .md TAL CUAL (mismas cifras, enlaces y separadores ➖; asunto = primera línea).
      No resumas, no reescribas, no completes ningún dato ausente.
   c) Si algo falló antes, añade UNA línea al principio diciendo qué falló, y envía igualmente el informe si existe.
```

## Cómo desplegar una versión nueva
1. Cambiar el código en `tracker/`, pasar `python -m unittest discover -s tests`.
2. `python tools/bundle.py --out release/tracker_bundle.py`, `sha256sum release/tracker_bundle.py`.
3. Commit y push; copiar el **hash del commit** (`git rev-parse HEAD`) y el sha256 del bundle en `{{COMMIT}}` y `{{BUNDLE_SHA256}}`.
   Fijar la URL a un commit evita que un cambio posterior en el repositorio altere lo que ejecuta la tarea.
4. Actualizar el texto de la tarea con `update_trigger` (o pegándolo en la web) y probar con «ejecutar ahora».

## Notas
- El repositorio es público, por eso la tarea puede descargar el bundle con `curl` sin credenciales. Si lo haces privado, hará falta un token
  guardado como credencial de red del entorno (`raw.githubusercontent.com`).
- Con disco persistente propio (servidor, cron, systemd) todo esto sobra: usa `--db` apuntando a una ruta fija.
- Código de salida: 0 correcto · 1 error · 2 sin precios verificados · 3 correo no enviado (informe guardado) · 64 uso incorrecto.
