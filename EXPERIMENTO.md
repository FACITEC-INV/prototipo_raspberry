# Experimento de sincronización y turbidez en M2

## Réplica acelerada de envíos

Desde la raíz del proyecto, ejecutar `python replicar_envios.py` para una
simulación local sin Arduino, sin red y sin esperas. Requiere el modo
experimental activo. Lee todas las mediciones de sensores.db, incluso las
ya enviadas, mediante una copia aislada. Usa las fechas actuales de lectura,
incluido cualquier ajuste horario aplicado previamente.

Cada ejecución crea una carpeta replica_local o replica_api_real con fecha
y hora en el directorio experimental. Contiene replica.db, resumen.json,
ciclos.csv y los registros experimentales. El CSV de turbidez queda vacío
porque no se está adquiriendo una señal nueva.

La primera lectura fija el inicio. Cada ventana de dos minutos incluye el
inicio y excluye el extremo final. Se omiten ventanas vacías. Se puede variar
la duración con `--minutos`. Se mantienen los lotes iniciales, pesos y semilla
del JSON. Cada ciclo virtual admite un solo intento. Si falla, el ciclo
siguiente se dedica a retransmitir el lote original. Una vez confirmado,
el siguiente ciclo libre agrupa hasta 1.000 lecturas pendientes, incluidas
las acumuladas durante los reintentos. Si hace falta, la réplica continúa
después de la última ventana de adquisición para completar los envíos.
Se detiene tras cuatro intentos fallidos del mismo lote o ante 401, 403, 429 o falta de
token. Una nueva ejecución crea UUID nuevos y vuelve a procesar toda la base.

La opción `--api-real` envía los datos mediante HTTPS a la API configurada.
Usar un destino de pruebas para evitar duplicar datos. No ejecutar junto con
app.py. No se consulta el intervalo al servidor. Cada POST espera su respuesta
antes del siguiente. En la modalidad local se emula LOTE_GUARDADO. Los éxitos
locales no prueban la persistencia ni la deduplicación del servidor.

Al terminar, experimental_sync.csv usa envio_virtual de ciclos.csv como
timestamp y hora de inicio del POST. La respuesta virtual suma la latencia
medida. Los campos HTTP quedan vacíos cuando no hubo solicitud. El CSV
original se conserva en respaldo/. La latencia HTTP
solo se mide con API real. El tráfico acelerado puede alterar la latencia y la carga del
servidor respecto de una prueba con dos minutos reales entre ciclos.

### Métricas de la réplica HTTPS

Ejecutar `python analizar_replica.py experimentos/replica_api_real_FECHA_HORA`
con la ruta de la ejecución terminada. El script genera metricas.json y
mediciones.csv en un subdirectorio nuevo sin hacer solicitudes HTTP.

- La latencia de red mide el POST completo con reloj monotónico. El historial
  incluye respuestas intermedias por renovación de credenciales. Los cálculos
  de latencia toman el último POST completado de cada intento.
- La recuperación acelerada de ciclos.csv usa reloj monotónico desde el inicio
  del primer intento hasta terminar el intento que actualiza la copia local,
  incluido el registro de eventos. recovery_time_ms del CSV de sincronización
  mide con reloj UTC desde el primer intento fallido hasta actualizar SQLite.
  La recuperación virtual representa el número de intervalos modelados.
- Los retardos con referencia virtual_response usan la hora virtual del
  intento más la latencia HTTP. recovery_time_ms conserva la duración medida.
  Para recuperación virtual consultar recuperacion_virtual_s en ciclos.csv.
  En el respaldo, los campos con referencia historical_to_response o historical_to_stored_at
  miden la antigüedad de las fechas ajustadas al procesarse la réplica.
  No representan el retardo de una captura en vivo.
- Por medición, primer_ack_modelado_ms suma la espera hasta el envío virtual
  y la latencia HTTP del primer ACK válido, incluso si se ignoró. El cierre
  local modelado suma la espera hasta el intento aceptado y su duración.
  Son estimaciones con ventanas fijas, sin modelar competencia entre lotes.
- Los campos de turbidez de SQLite resumen las mediciones persistidas.
  Los campos de tramas crudas del resumen quedan vacíos durante la réplica.
  LOTE_GUARDADO confirma la respuesta de la API, sin demostrar la unicidad
  de los registros en la base central.

## Preparación

1. Desde el directorio de la aplicación, con el entorno de M2 activo, ejecutar
   `python -m unittest -q test_experimental`. Usa SQLite temporal y dobles HTTP y serie.
   Las dependencias siguen siendo las de `requirements.txt`.
2. Antes de habilitar pérdidas de confirmación, comprobar en un entorno de ensayo
   que el servidor deduplica por dispositivo y lote y devuelve un indicador booleano
   explícito al repetir un POST. Comparar el conteo y los identificadores en la base
   central antes y después de repetirlo. El cliente solo puede medir lo que declara
   la API. El repositorio no trae el backend ni una respuesta de duplicado de referencia.
3. Detener M2, editar el bloque `experimental` de `config.json` y volver a iniciar
   el servicio habitual o ejecutar `python app.py` desde el proyecto. Usar una
   sola instancia. Repetir el procedimiento con `enabled` en `false` para desactivar.
   Finalizar los pendientes antes de cambiar de modo, de dispositivo o de directorio.
   Al desactivar se vuelve al contrato habitual, sin la comprobación experimental
   adicional para confirmaciones ignoradas.

| Parámetro | Predeterminado | Uso |
|---|---|---|
| enabled | false | Usar el booleano true para activar al arrancar |
| initial_normal_batches | 2 | Lotes nuevos sin simulación antes del sorteo. Usar 0 para sortear desde el inicio |
| connection_failure_pct | 30 | Omitir el POST del lote |
| ack_loss_pct | 30 | Ignorar un ACK válido |
| normal_pct | 40 | Enviar sin intervención |
| seed | 42 | Entero para reproducir la asignación |
| directory | experimentos | Ruta absoluta o relativa al directorio de trabajo |

Los lotes iniciales se registran como INITIAL_NORMAL. Se cuentan por UUID en
la tabla trial de sensores.db. Los reinicios y el cambio de directorio conservan
el avance. Los reintentos, lotes heredados y envíos de cierre no consumen cupos.
Los dos primeros lotes nuevos usan el POST habitual incluso si hay errores
reales. Desde el tercero se aplica el sorteo sin alterar la secuencia aleatoria.

Los tres pesos deben estar entre 0 y 100 y sumar 100. Una configuración activa
inválida impide iniciar el ensayo. Para probar un escenario se puede usar 100/0/0,
0/100/0 o 0/0/100. La selección es aleatoria, sin cuotas exactas. La semilla se
combina con el índice acumulado de lotes nuevos en la tabla SQLite `trial`.
Cambiar de directorio conserva ese índice. Registrar la versión de Python y usar
una base de ensayo nueva para repetir la secuencia desde cero. Conservar la base
original. Se mantienen los intervalos existentes (300 s y 15 min en la configuración
entregada) y la negociación del intervalo con el servidor. La simulación solo
afecta al POST de lecturas. La consulta de configuración continúa.
El diagnóstico de Raspberry Pi se omite cuando `experimental.enabled` es
`true` y siempre en Windows. Reiniciar M2 para aplicar el cambio.

## Cierre desde la consola

Con el modo experimental activo, pulsar Ctrl+C en la terminal interactiva
de M2. Responder `s` para continuar o `n` para cerrar y pulsar Enter.
Mientras se espera la respuesta los servicios siguen activos. Con `n` se
detiene la adquisición, se espera el envío en curso y se intenta enviar cada
lote pendiente una vez sin simular fallos. Las lecturas sin lote se agrupan
como FINAL y los reintentos conservan el escenario original. Si falta una
confirmación válida, las lecturas quedan pendientes en SQLite para el próximo
arranque. Consultar FINAL_SEND_START y FINAL_SEND_END en el registro.
El botón Detener de VS Code, SIGTERM y el servicio sin terminal no presentan
la pregunta ni solicitan el envío final.

## Persistencia y contrato

El código original ya asignaba un UUID a un máximo de 1000 filas sin lote,
retomaba primero el pendiente más antiguo y marcaba `is_send` por ID. Ahora el
orden desempata por ID. Las filas nuevas esperan otro lote. La tabla auxiliar
guarda el escenario, contador reservado antes de enviar, primer fallo y si hubo
ACK válido. Un lote previo sin historial se etiqueta PREEXISTING y se envía
sin simulación. Su contador empieza en el primer intento observado.

En modo experimental se mantiene la condición HTTP 200/201 y JSON con
`success` estrictamente true. Si viene `loteId` debe coincidir. En la raíz
o en el objeto `response`, el adaptador `parse_ack` de `experimental.py`
admite `alreadyStored`, `already_stored` o `yaAlmacenado` booleanos.
Son convenciones a validar con el servidor. Si usa otra clave, adaptar el lector
antes del ensayo. Una marca ausente queda vacía. Tras un ACK previamente válido,
M2 acepta `"response": "LOTE_GUARDADO"` aunque no haya marca de duplicado.
También acepta una marca explícita de duplicado verdadera. Si faltan ambas
confirmaciones, el lote sigue pendiente con DUPLICATE_NOT_CONFIRMED.
Un fallo original real en ACK_LOSS nunca activa una simulación posterior.
RECOVERY_SUCCESS sin marca de duplicado expresa recuperación local, sin evidencia
independiente de una inserción nueva. Solo DUPLICATE_BATCH_ACK acredita la declaración
explícita de duplicado. La actualización local exige el total de filas en una transacción.

## Archivos y análisis

Con `app.service` y la ruta por defecto, los archivos quedan en
`/home/inv/prototipo_raspberry/experimentos/`. Los hilos agregan filas bajo un
bloqueo compartido. Se recomienda un directorio distinto para cada campaña y
mantenerlo en los reinicios. Detener con Ctrl+C o SIGTERM para cerrar el registro.
Desde el directorio del proyecto ejecutar, por ejemplo,

```sh
python analizar_experimento.py experimentos
tar -czf "m2-$(date +%Y%m%d-%H%M%S).tar.gz" experimentos/
```

Copiar el archivo comprimido para el análisis. Evitar incluir config.json.
El script usa solo la biblioteca estándar y crea `resumen_<fecha_hora>.json`
sin reemplazar archivos. Puede ejecutarse sobre una copia de los CSV.

* **experimental_sync.csv** contiene una fila por intento lógico de lote.
  `http_history` conserva pares estado y milisegundos de POST completados,
  incluido el 401 si se renueva el token. Las columnas HTTP individuales y las
  estadísticas usan el último POST, medido con perf_counter alrededor de
  requests sin streaming. Excluyen la renovación, el análisis JSON y SQLite.
  Sin respuesta completa la latencia queda vacía. Se incluyen respuestas HTTP
  de error. `server_response` es una proyección JSON de los campos reconocidos
  de la respuesta real. Se excluyen cabeceras, texto libre y credenciales.
* Las marcas del intento usan UTC. Las mediciones usan la hora local de SQLite
  con el desfase de la Raspberry. Sincronizar los relojes y mantener la zona.
  `synchronization_delay_ms` parte de la primera lectura y
  `last_measurement_delay_ms` de la última. El destino es `storedAt`,
  `stored_at` o `fechaAlmacenamiento` ISO 8601 con zona si existe.
  En otro caso se usa la recepción del ACK, incluso cuando se ignora
  (`delay_reference`). En reenvíos esta aproximación puede sobreestimar el
  tiempo hasta la persistencia. La recuperación va desde el inicio del primer
  intento fallido hasta completar la actualización local, incluidos los intervalos
  y los reinicios. Un ajuste del reloj puede sesgar estas diferencias.
* **experimental_turbidity_raw.csv** conserva la línea, incluidos terminadores
  y bytes UTF-8 inválidos escapados, y el texto del valor antes del parser de M2.
  Las líneas que empiezan por Turbidez se registran también durante la espera.
  Solo la última lectura aceptada en la ventana de adquisición puede tener
  `stored_turbidity`. El parser original puede guardar un prefijo numérico de
  una trama inválida. El análisis excluye las inválidas de los cálculos numéricos.
  M2 asocia `Voltaje (V): 4.1877` con la siguiente línea `Turbidez (NTU): 45.8`.
  Si aparece otra etiqueta intermedia, descarta el voltaje pendiente.
  También admite el formato en una sola línea
  `Turbidez (NTU): <ntu>;voltage=<voltios>;adc_value=<adc>`
  con los valores observados de la misma muestra, punto decimal y fin de línea.
  Omitir campos no disponibles. M2 no los estima. Las tramas con indicios de
  credenciales se enmascaran.
* **experimental_events.log** contiene un objeto JSON por línea con inicio,
  pesos en el orden de la tabla, semilla, eventos por UUID y cierre.
  Revisar también sistema.log por errores de escritura. Un corte abrupto puede
  dejar un intento reservado sin fila CSV o perder tramas en memoria. SQLite
  y los archivos no comparten una transacción.

Los porcentajes de `per_attempt` usan intentos y los de `per_batch` y
`scenarios` usan lotes distintos por dispositivo. Los indicadores pueden
superponerse. Las mediciones se suman una vez por lote. Pendiente significa
sin actualización local observada en esos CSV. Las latencias se agrupan por
escenario asignado y también por fase. La recuperación se agrupa por primer
fallo efectivo. Se usa desviación muestral (nulo con una muestra) y percentil
95 lineal sobre el índice 0,95 × (n − 1). Con cero observaciones se informa n=0.
Las pruebas controladas no producen evidencia sobre el prototipo físico.
