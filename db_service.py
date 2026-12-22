import threading
from peewee import Model, SqliteDatabase, BooleanField, FloatField, DateTimeField, UUIDField
from datetime import datetime, timedelta
from uuid import uuid4
from logs_service import log
from conf_service import cargar_config

# ------------------------------------------------------------------------------
# SECCIÓN: CONFIGURACIÓN DE LA BASE DE DATOS
# ------------------------------------------------------------------------------

db = SqliteDatabase(
        'sensores.db',
        pragmas={
            'journal_mode': 'wal',          # Activa el modo WAL para concurrencia
            'cache_size': -1024 * 128,      # 128MB de caché para mejorar velocidad
            'foreign_keys': 1,              # Enforce integridad referencial
            'ignore_check_constraints': 0,
            'synchronous': 1                # Modo Normal, recomendado para WAL
        }
     )

# ------------------------------------------------------------------------------
# SECCIÓN: MODELOS
# ------------------------------------------------------------------------------

class BaseModel(Model):
    class Meta:
        database = db

class Lectura(BaseModel):
    """ Modelo para la base de datos """
    id = UUIDField(primary_key=True, default=uuid4)
    timestamp = DateTimeField(default=datetime.now)
    od = FloatField(null=True)
    ph = FloatField(null=True)
    con = FloatField(null=True)
    tur = FloatField(null=True)
    tsd = FloatField(null=True)
    tem = FloatField(null=True)
    is_send=BooleanField(null=False, default=False)
    lote_id = UUIDField(null=True)

# ------------------------------------------------------------------------------
# SECCIÓN: OPERACIONES CRUD
# ------------------------------------------------------------------------------

def init_db():
    with db:
        db.create_tables([Lectura], safe=True)
        log.info("[DBSERVICE] Base de datos iniciada.")


def guardar_lectura(data):
    """
    Persiste una nueva lectura de sensores en la base de datos local.
    
    Args:
        data (dict): Diccionario que contiene los valores de los sensores 
                     (ph, od, con, tur, tsd, tem). Las llaves deben coincidir 
                     con los nombres de los campos del modelo Lectura.

    Returns:
        Lectura: La instancia del objeto creado con su ID (UUID) y timestamp generados.
    """
    with db.atomic():
        return Lectura.create(**data)

 
def actualizar_enviados(lista_ids):
    """Actualiza el is_send a True para los registros confirmados.

    Args:
        lista_ids (list): Lista de IDs (UUID o Integer) recuperados de la DB.

    Returns:
        int: Cantidad de registros actualizados exitosamente.

    Raises:
        En caso de falla envía 0
    """
    if not lista_ids: return 0

    with db.atomic():
        try:
            query = Lectura.update(is_send=True).where(Lectura.id << lista_ids)
            filas_afectadas = query.execute()
            log.info(f"[DBSERVICE] {filas_afectadas} registros marcados como enviados.")
            return filas_afectadas

        except Exception as e:
            log.error(f"[DBSERVICE] Error al actualizar los registros: {e}")
            return 0


def obtener_pendientes():
    """ 
    Obtiene todas las lecturas con estado is_send False. 

    Returns:
        Lectura (list): Lista de las lecturas pendientes de ser enviadas

    Raises: 
        En caso de cualquier error se envía una lista vacía
    """
    with db:
        try:
            return list(
                    Lectura.select()
                    .where(Lectura.is_send==False)
                    .order_by(Lectura.timestamp.asc(), Lectura.id.asc())
                    .limit(1000)
                    .dicts()
                )

        except Exception as e:
            log.error(f"[DBSERVICE] Error al recuperar pendientes: {e}")
            return []


def lotes_al_cerrar():
    """Con la adquisición detenida, visitar cada lote una sola vez."""
    pendientes = Lectura.select().where(Lectura.is_send == False)
    ids = list(pendientes.select(Lectura.lote_id)
               .where(Lectura.lote_id.is_null(False)).distinct().scalars())
    for lote_id in ids:
        filas = pendientes.where(Lectura.lote_id == lote_id).order_by(Lectura.timestamp, Lectura.id)
        yield lote_id, list(filas.dicts()), True
    while True:
        lote_id, filas = crear_lote_pendiente()
        if not lote_id:
            break
        yield lote_id, filas, False


def contar_pendientes():
    return Lectura.select().where(Lectura.is_send == False).count()


def obtener_lote_pendiente():
    """
    Retoma el lote no enviado más antiguo (según la lectura más antigua).

    Returns:
        tuple: (lote_id, lecturas) o (None, []) si no hay lotes pendientes.
    """
    with db:
        try:
            primera = (
                Lectura.select(Lectura.lote_id)
                .where((Lectura.is_send == False) & (Lectura.lote_id.is_null(False)))
                .order_by(Lectura.timestamp.asc(), Lectura.id.asc())
                .first()
            )
            if primera is None or primera.lote_id is None:
                return None, []

            lote_id = primera.lote_id
            lecturas = list(
                Lectura.select()
                .where((Lectura.is_send == False) & (Lectura.lote_id == lote_id))
                .order_by(Lectura.timestamp.asc(), Lectura.id.asc())
                .dicts()
            )
            return lote_id, lecturas
        except Exception as e:
            log.error(f"[DBSERVICE] Error al recuperar lote pendiente: {e}")
            return None, []


def crear_lote_pendiente(limite=1000):
    """
    Crea un lote nuevo asignando un UUID común a hasta `limite` lecturas
    pendientes que todavía no tienen lote.

    Returns:
        tuple: (lote_id, lecturas) o (None, []) si no hay lecturas sin lote.
    """
    with db.atomic():
        try:
            filas = list(
                Lectura.select(Lectura.id)
                .where((Lectura.is_send == False) & (Lectura.lote_id.is_null(True)))
                .order_by(Lectura.timestamp.asc(), Lectura.id.asc())
                .limit(limite)
                .tuples()
            )
            ids = [fila[0] for fila in filas]
            if not ids:
                return None, []

            lote_id = uuid4()
            Lectura.update(lote_id=lote_id).where(Lectura.id << ids).execute()
            lecturas = list(
                Lectura.select()
                .where((Lectura.is_send == False) & (Lectura.lote_id == lote_id))
                .order_by(Lectura.timestamp.asc(), Lectura.id.asc())
                .dicts()
            )
            return lote_id, lecturas
        except Exception as e:
            log.error(f"[DBSERVICE] Error al crear lote pendiente: {e}")
            return None, []


def obtener_o_crear_lote_pendiente(con_origen=False):
    """
    Retoma el lote pendiente más antiguo o crea uno nuevo si no existe.
    """
    lote_id, lecturas = obtener_lote_pendiente()
    if lote_id is not None:
        return (lote_id, lecturas, True) if con_origen else (lote_id, lecturas)
    nuevo = crear_lote_pendiente()
    return (*nuevo, False) if con_origen else nuevo


def eliminar_lecturas_antiguas(dias=30):
    """
    Realiza la limpieza de registros antiguos para optimizar espacio en disco.
    Solo debe invocarse después de asegurar que los datos han sido sincronizados.

    Args:
        dias: Días de retención.
    """
    try:
        limite_fecha = datetime.now() - timedelta(days=int(dias))
        query = Lectura.delete().where(
            (Lectura.timestamp < limite_fecha) & (Lectura.is_send == True)
        )
        eliminados = query.execute()
        if eliminados > 0:
            log.info(f"[DBSERVICE] Se eliminaron {eliminados} registros antiguos.")

    except Exception as e:
        log.error(f"[DBSERVICE] Error al eliminar registros antiguos.")


def obtener_fecha_ultimo_registro():
    """
    Recupera la fecha del registro más reciente.
    
    Returns:
        datetime: El timestamp de la última lectura o None si no hay registros.
    """
    with db:
        try:
            return (Lectura.select(Lectura.timestamp)
                    .order_by(Lectura.timestamp.desc())
                    .scalar())
        except Exception as e:
            log.error(f"[DBSERVICE] Error al obtener último timestamp: {e}")
            return None


# ------------------------------------------------------------------------------
# SECCIÓN: HILO DE MANTENIMIENTO
# ------------------------------------------------------------------------------

_mantenimiento_timer = None

def _tarea_mantenimiento():
    """
    Ejecuta el bucle infinito de limpieza programada de la base de datos.
    
    Recupera la configuración de retención en cada ciclo para permitir 
    cambios dinámicos, ejecuta la eliminación de registros antiguos y entra en 
    estado de reposo durante 24 horas.
    """
    global _mantenimiento_timer

    try:
        log.info("[DBSERVICE] Iniciando limpieza de base de datos...")
        dias = cargar_config().get("dias_retencion_local", 30)
        eliminar_lecturas_antiguas(dias)

    except Exception as e:
        log.error(f"[DBSERVICE] Error en el servicio de mantenimiento: {e}")

    # Programar el timer para dentro de 24 horas (86400 segundos)
    _mantenimiento_timer = threading.Timer(86400, _tarea_mantenimiento)
    _mantenimiento_timer.daemon = True
    _mantenimiento_timer.start()


def iniciar_mantenimiento():
    """Inicializa el hilo de mantenimiento de la base de datos."""
    log.info("[DBSERVICE] Servicio de mantenimiento iniciado.")
    _tarea_mantenimiento()


def detener_mantenimiento():
    """
    Detiene el ciclo de mantenimiento de forma segura.
    """
    global _mantenimiento_timer
    if _mantenimiento_timer:
        _mantenimiento_timer.cancel()
        log.info("[DBSERVICE] Servicio de mantenimiento finalizado")
