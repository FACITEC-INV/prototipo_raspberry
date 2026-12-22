import threading

import requests

from conf_service import actualizar_config, cargar_config
from logs_service import log

_refresh_lock = threading.Lock()


def _extraer_token(config):
    token = config.get("device_token")
    if not isinstance(token, str) or not token.strip():
        return None
    return token.strip()


def _enviar_con_token(method, url, token, kwargs):
    opciones = dict(kwargs)
    headers = dict(opciones.pop("headers", None) or {})
    headers["Authorization"] = f"Bearer {token}"
    medir = opciones.pop("medir", None)
    if medir:
        return medir(requests.request, method, url, headers=headers, **opciones)
    return requests.request(method, url, headers=headers, **opciones)


def _renovar_token(token_fallido):
    """
    Renueva el JWT ante un 401. Serializa la renovación con _refresh_lock y
    reutiliza el token actual si otro hilo ya lo actualizó.
    """
    with _refresh_lock:
        config_actual = cargar_config()
        token_actual = _extraer_token(config_actual)

        if token_actual is None:
            log.warning("[AUTH] No hay device_token configurado para renovar.")
            return None

        if token_actual != token_fallido:
            log.info("[AUTH] Token ya actualizado por otro hilo; se reutiliza el actual.")
            return token_actual

        base_url = config_actual.get("base_url")
        dispositivo_id = config_actual.get("dispositivo_id")
        if not base_url or not dispositivo_id:
            log.error("[AUTH] Configuración incompleta para renovar el token.")
            return None

        url = f"{base_url}/sync/refresh-token"
        try:
            response = requests.post(
                url,
                json={"dispositivoId": dispositivo_id},
                headers={
                    "Authorization": f"Bearer {token_actual}",
                    "Content-Type": "application/json",
                },
                timeout=(10, 10),
            )

            if response.status_code != 200:
                log.error(f"[AUTH] Error al renovar token: HTTP {response.status_code}")
                return None

            try:
                data = response.json()
            except ValueError as e:
                log.error(f"[AUTH] Respuesta no JSON al renovar token: {e}")
                return None

            nuevo_token = data.get("response") if isinstance(data, dict) else None
            if (
                not isinstance(data, dict)
                or data.get("success") is not True
                or not isinstance(nuevo_token, str)
                or not nuevo_token.strip()
            ):
                log.error("[AUTH] Respuesta inválida al renovar token.")
                return None

            nuevo_token = nuevo_token.strip()
            actualizar_config({"device_token": nuevo_token})
            log.info("[AUTH] Token JWT renovado correctamente.")
            return nuevo_token

        except requests.exceptions.RequestException as e:
            log.error(f"[AUTH] Error de conexión al renovar token: {e}")
            return None
        except Exception as e:
            log.error(f"[AUTH] Error inesperado al renovar token: {e}")
            return None


def request_con_jwt(method, url, *, reintentar_401=False, **kwargs):
    """
    Realiza una petición HTTP agregando el header Authorization Bearer.

    Si no hay token configurado, registra un warning y devuelve None sin
    enviar la petición. Si el servidor responde 401, renueva el token; cuando
    reintentar_401 es True reenvía una única vez la petición con el token
    nuevo.
    """
    token = _extraer_token(cargar_config())
    if token is None:
        log.warning("[AUTH] device_token ausente o vacío; se omite la petición HTTP.")
        return None

    response = _enviar_con_token(method, url, token, kwargs)

    if response.status_code != 401:
        return response

    log.warning("[AUTH] El servidor respondió 401; renovando token.")
    nuevo_token = _renovar_token(token)
    if nuevo_token is None:
        return response

    if not reintentar_401:
        return response

    log.info("[AUTH] Reintentando petición con el token renovado.")
    return _enviar_con_token(method, url, nuevo_token, kwargs)
