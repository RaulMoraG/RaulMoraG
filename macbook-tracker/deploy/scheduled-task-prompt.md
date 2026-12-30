# Texto para la tarea programada de Claude (planificador en la nube)

Pegar como prompt de la tarea (a las 08:00, hora de Bélgica). Es corto a propósito: el modelo NO calcula ni redacta precios, solo ejecuta y reenvía.

```
Ejecuta el seguimiento de precios de MacBook y reenvíame el informe SIN modificarlo.

1. Descarga tracker_bundle.py de la carpeta de Drive «tarea macbook» (o clona el repositorio) y la base de datos
   prices.db de esa misma carpeta, si existe, en un directorio de trabajo.
2. Ejecuta:  python3 tracker_bundle.py --db prices.db run --no-mail --trigger scheduled-task
3. Lee out/informe-AAAA-MM-DD.md y envíamelo por correo TAL CUAL (mismo texto, mismas cifras y enlaces; asunto: primera línea
   del archivo). No resumas, no reescribas, no completes ningún precio ausente ni uses datos de días anteriores como actuales.
4. Sube la base actualizada prices.db a la carpeta de Drive (crea archivo nuevo y manda el anterior a la papelera) y,
   cada domingo, también  python3 tracker_bundle.py --db prices.db backup --out copia/  y sube copia/observations.csv.
5. Si el comando termina con código distinto de 0, dime el código y las últimas líneas del log (2 = ningún precio
   verificado, 3 = correo no enviado) y envía igualmente el informe si existe.
```

Notas:
- Si el entorno de la tarea tiene un disco/volumen persistente, usa `--db` apuntando allí y omite los pasos de Drive.
- Sin almacenamiento persistente, la base viaja a Drive: SQLite sigue siendo la base principal, Drive solo guarda su copia.
- Código de salida: 0 correcto · 1 error · 2 sin precios verificados · 3 correo no enviado (informe guardado) · 64 uso incorrecto.
