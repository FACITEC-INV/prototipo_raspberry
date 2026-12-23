"""Reproduce los envíos de M2 sobre una copia aislada, sin Arduino ni esperas."""
import argparse
import csv
import json
import logging
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import experimental as exp
from analizar_experimento import analyze
from conf_service import cargar_config
from db_service import Lectura, db
from logs_service import log
from sync_service import payload_lote


class ConfirmacionLocal:
    """Emula el contrato observado. No acredita persistencia en la API."""
    status_code = 200

    def __init__(self, payload):
        self.batch = payload["loteId"]

    def json(self):
        return {"success": True, "response": "LOTE_GUARDADO", "loteId": self.batch}


def siguiente_lote(lecturas, cursor, reloj, intervalo):
    """Reservar el siguiente ciclo libre y agrupar las lecturas acumuladas."""
    espera = lecturas[cursor]["timestamp"] - reloj
    fin = reloj + max(1, espera // intervalo + 1) * intervalo
    limite = min(len(lecturas), cursor + 1000)
    pos = cursor
    while pos < limite and lecturas[pos]["timestamp"] < fin:
        pos += 1
    return fin, lecturas[cursor:pos]


def ejecutar(config, carpeta, intervalo, real):
    lecturas = list(Lectura.select().order_by(Lectura.timestamp, Lectura.id).dicts())
    if not lecturas:
        raise ValueError("La base no tiene mediciones.")
    modo = "API_REAL" if real else "SIMULACION_LOCAL"
    exp.event("REPLAY", mode=modo, seconds=intervalo.total_seconds(), records=len(lecturas))
    with (carpeta / "ciclos.csv").open("x", newline="", encoding="utf8") as archivo:
        out = csv.writer(archivo)
        out.writerow(["modo", "fin_ventana", "envio_virtual", "lote_id", "intento",
                      "lecturas", "escenario", "evento", "recuperacion_virtual_s",
                      "duracion_intento_ms", "recuperacion_acelerada_ms"])
        reloj = lecturas[0]["timestamp"]
        cursor = numero = 0
        while cursor < len(lecturas):
            fin, filas = siguiente_lote(lecturas, cursor, reloj, intervalo)
            numero += 1
            lote = uuid4()
            Lectura.update(lote_id=lote).where(Lectura.id.in_([r["id"] for r in filas])).execute()
            payload = payload_lote(config["dispositivo_id"], lote, filas)
            primer_envio = fin
            inicio = time.perf_counter()
            for intento in range(4):
                instante = primer_envio + intervalo * intento
                reloj = instante
                antes = time.perf_counter()
                resultado = exp.send(config, lote, filas, payload, replay=True,
                                     local_ack=None if real else ConfirmacionLocal)
                despues = time.perf_counter()
                ok = resultado["local_status_updated"]
                out.writerow([modo, fin.isoformat(), instante.isoformat(), lote,
                              resultado["attempt_number"], len(filas),
                              resultado["experimental_scenario"], resultado["event_type"],
                              (instante-primer_envio).total_seconds() if intento and ok else "",
                              round((despues-antes)*1000, 3),
                              round((despues-inicio)*1000, 3) if intento and ok else ""])
                archivo.flush()
                if ok:
                    cursor += len(filas)
                    if numero <= 2 or numero % 25 == 0:
                        print(f"Lote {numero} confirmado, {len(filas)} lecturas.", flush=True)
                    break
                if resultado.get("http_status_code") in (401, 403, 429) or resultado.get("error_message") == "NO_TOKEN":
                    break
            if not ok:
                exp.event("REPLAY_STOP", lote, error=resultado.get("error_message"))
                print(f"Se detuvo en el lote {lote}: {resultado.get('error_message')}")
                return False
    return True


def aplicar_horario_virtual(carpeta):
    """Usar el reloj de ciclos.csv en el CSV de la réplica terminada."""
    ruta = carpeta / exp.SYNC
    with (carpeta / "ciclos.csv").open(encoding="utf8", newline="") as f:
        ciclos = list(csv.DictReader(f))
    tiempos = {(c["lote_id"], c["intento"]): c for c in ciclos}
    with ruta.open(encoding="utf8", newline="") as f:
        lector = csv.DictReader(f)
        campos = lector.fieldnames
        filas = list(lector)
    if len(tiempos) != len(ciclos) or len(filas) != len(ciclos):
        raise ValueError("No coinciden los intentos y los ciclos")
    for r in filas:
        c = tiempos.pop((r["batch_id"], r["attempt_number"]))
        if c["evento"] != r["event_type"]:
            raise ValueError("Evento distinto en ciclos.csv")
        zona = datetime.fromisoformat(r["first_measurement_timestamp"]).tzinfo
        inicio = datetime.fromisoformat(c["envio_virtual"]).replace(tzinfo=zona)
        r["timestamp"] = inicio.isoformat()
        if r["request_start_timestamp"]:
            r["request_start_timestamp"] = r["timestamp"]
        if r["response_timestamp"]:
            respuesta = inicio + timedelta(milliseconds=float(r["http_latency_ms"]))
            r["response_timestamp"] = respuesta.isoformat()
            if r["synchronization_delay_ms"]:
                for nombre, campo in (("first", "synchronization_delay_ms"), ("last", "last_measurement_delay_ms")):
                    fecha = datetime.fromisoformat(r[nombre + "_measurement_timestamp"])
                    r[campo] = round((respuesta - fecha).total_seconds() * 1000, 3)
        r["delay_reference"] = "virtual_response" if r["response_timestamp"] else "virtual_cycle"
    respaldo = carpeta / "respaldo" / exp.SYNC
    respaldo.parent.mkdir(exist_ok=True)
    if not respaldo.exists():
        shutil.copyfile(ruta, respaldo)
    temporal = ruta.with_suffix(".csv.tmp")
    with temporal.open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=campos)
        writer.writeheader()
        writer.writerows(filas)
    temporal.replace(ruta)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-real", action="store_true", help="Enviar las lecturas por HTTPS al servidor configurado")
    parser.add_argument("--minutos", type=int, default=2, help="Duración virtual de cada ventana")
    args = parser.parse_args()
    config = cargar_config()
    opt = config["experimental"]
    if opt.get("enabled") is not True or args.minutos <= 0:
        parser.error("Activa experimental.enabled y usa un intervalo positivo.")
    if args.api_real and not config["base_url"].startswith("https://"):
        parser.error("Se requiere HTTPS para la API real.")
    modo = "api_real" if args.api_real else "local"
    carpeta = Path(opt["directory"]) / datetime.now().strftime(f"replica_{modo}_%Y%m%d_%H%M%S_%f")
    carpeta.mkdir(parents=True)
    print("Resultados:", carpeta, flush=True)
    copia = carpeta / "replica.db"
    with closing(sqlite3.connect(Path("sensores.db").resolve().as_uri() + "?mode=ro", uri=True)) as origen:
        with closing(sqlite3.connect(copia)) as destino:
            origen.backup(destino)
    db.init(str(copia))
    opt["directory"] = str(carpeta)
    config["intervalo_actualizacion_min"] = args.minutos
    log.setLevel(logging.WARNING)
    try:
        db.create_tables([exp.Trial])
        with db.atomic():
            exp.Trial.delete().execute()
            Lectura.update(is_send=False, lote_id=None).execute()
        exp.start(config)
        completo = ejecutar(config, carpeta, timedelta(minutes=args.minutos), args.api_real)
        aplicar_horario_virtual(carpeta)
        resumen = analyze(carpeta)
        resumen.update(modo=modo, completo=completo, minutos_virtuales=args.minutos,
                       pendientes_sqlite=Lectura.select().where(Lectura.is_send == False).count())
        with (carpeta / "resumen.json").open("x", encoding="utf8") as archivo:
            json.dump(resumen, archivo, indent=2)
        print(f"{resumen['measurements']} lecturas agrupadas, {resumen['batches']} lotes, "
              f"{resumen['attempts']} intentos, {resumen['pendientes_sqlite']} lecturas pendientes.")
        if not completo:
            raise SystemExit(1)
    finally:
        exp.stop()
        if not db.is_closed():
            db.close()


if __name__ == "__main__":
    main()
