import json
import os
import tempfile
import threading

CONFIG_PATH = 'config.json'

_config_lock = threading.RLock()


def _escribir_config_atomico(config):
    """
    Escribe la configuración en un archivo temporal y lo reemplaza
    atómicamente. Debe llamarse con _config_lock adquirido.
    """
    directorio = os.path.dirname(os.path.abspath(CONFIG_PATH))
    fd, ruta_temporal = tempfile.mkstemp(
        prefix='.config.', suffix='.tmp', dir=directorio
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(ruta_temporal, CONFIG_PATH)
    except Exception:
        try:
            os.unlink(ruta_temporal)
        except OSError:
            pass
        raise


def cargar_config():
    with _config_lock:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)


def guardar_config(config):
    with _config_lock:
        _escribir_config_atomico(config)


def actualizar_config(cambios=None, **kwargs):
    """
    Actualiza solo las claves indicadas de la configuración de forma
    sincronizada y atómica, conservando el resto de los valores actuales.
    """
    nuevos_valores = dict(cambios or {})
    nuevos_valores.update(kwargs)
    with _config_lock:
        config = cargar_config()
        config.update(nuevos_valores)
        _escribir_config_atomico(config)
        return config


def config_lock():
    """Devuelve el lock reentrante de configuración."""
    return _config_lock
