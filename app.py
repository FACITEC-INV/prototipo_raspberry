import os
import time
import signal
import sys
import experimental as exp
from conf_service import cargar_config
from logs_service import log
from db_service import init_db, guardar_lectura, iniciar_mantenimiento, detener_mantenimiento
from sensor_service import iniciar_lectura, detener_lectura
from sync_service import iniciar_sincronizacion, detener_sincronizacion, enviar_restantes
from health_service import iniciar_diagnostico, detener_diagnostico

app_is_running = False
diagnostico_activo = False


def usar_diagnostico(config):
    return os.name != "nt" and config.get("experimental", {}).get("enabled") is not True

def continuar_experimento():
    while True:
        try:
            opcion = input("\n¿Continuar el experimento? [s/n] (n detiene la lectura y envía los pendientes): ").strip().casefold()
        except (EOFError, KeyboardInterrupt):
            return False
        if opcion in ("s", "si", "sí"):
            return True
        if opcion in ("n", "no"):
            return False
        print("Responde s o n.")


def main():
    global app_is_running, diagnostico_activo
    try:
        log.info("[MAIN] === Iniciando Sistema de Monitoreo FACITEC ===")
        init_db()
        log.info("[MAIN] Iniciando servicio de sensores...")
        config = cargar_config()
        exp.start(config)
        if exp.active:
            signal.signal(signal.SIGTERM, lambda *_: detener_sistema())
        iniciar_lectura(guardar_lectura)
        log.info("[MAIN] Iniciando servicio de mantenimiento...")
        iniciar_mantenimiento()
        log.info("[MAIN] Iniciando servicio de sincronización...")
        iniciar_sincronizacion()
        if usar_diagnostico(config):
            log.info("[MAIN] Iniciando servicio de diagnóstico...")
            diagnostico_activo = True
            iniciar_diagnostico(detener_sistema)
        else:
            log.info("[MAIN] Diagnóstico de Raspberry Pi omitido por Windows o modo experimental.")
        interactivo = exp.active and sys.stdin is not None and sys.stdin.isatty()
        if interactivo:
            log.info("[MAIN] Ctrl+C para decidir si continuar o enviar pendientes y salir.")
        else:
            log.info("[MAIN] Servicios iniciados. Presione Ctrl+C para salir.")
        app_is_running = True
        # Mantiene vivo el proceso principal
        while app_is_running:
            try:
                time.sleep(3)
            except KeyboardInterrupt:
                if not interactivo:
                    raise
                if continuar_experimento():
                    log.info("[MAIN] El experimento continúa.")
                    continue
                detener_sistema()
                enviar_restantes(cargar_config())
                break
    except KeyboardInterrupt:
        log.warning("[MAIN] Deteniendo servicios...")
        detener_sistema()
    except Exception as e:
        log.error(f"[MAIN] Error no controlado en el hilo principal: {e}")
        detener_sistema()
    finally:
        exp.stop()


def detener_sistema():
    global app_is_running, diagnostico_activo
    log.info("[MAIN] Iniciando secuencia de apagado.")
    if exp.active:
        exp.closing = True
    detener_lectura()
    detener_mantenimiento()
    detener_sincronizacion()
    if diagnostico_activo:
        detener_diagnostico()
        diagnostico_activo = False
    app_is_running = False


if __name__ == "__main__":
    main()

