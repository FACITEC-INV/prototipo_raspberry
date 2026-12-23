"""Complementa resumen.json con métricas de la réplica HTTPS, sin reenviar datos."""
import argparse
import csv
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID

from analizar_experimento import analyze, rows, stats


def calcular(carpeta):
    intentos = list(rows(carpeta, "experimental_sync.csv"))
    ciclos = list(rows(carpeta, "ciclos.csv"))
    if not ciclos or len(ciclos) != len(intentos):
        raise ValueError("Revisar los intentos y ciclos antes de analizar.")
    lotes = defaultdict(list)
    latencias = defaultdict(list)
    recuperaciones = defaultdict(list)
    for r, c in zip(intentos, ciclos):
        if (c["modo"] != "API_REAL" or c["lote_id"] != r["batch_id"]
                or c["intento"] != r["attempt_number"] or c["evento"] != r["event_type"]):
            raise ValueError("Se requieren ciclos HTTPS alineados con los intentos.")
        lote = lotes[r["batch_id"]]
        if lote and any(r[k] != lote[0][0][k] for k in (
                "record_count", "first_measurement_timestamp", "last_measurement_timestamp",
                "experimental_scenario")):
            raise ValueError("Cambió el lote durante la retransmisión")
        lote.append((r, c))
        if r["http_latency_ms"]:
            latencias[r["event_type"]].append(float(r["http_latency_ms"]))
        if c["recuperacion_acelerada_ms"]:
            recuperaciones[r["first_failure"]].append(float(c["recuperacion_acelerada_ms"]))

    uri = (carpeta / "replica.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        datos = db.execute("SELECT id,timestamp,lote_id,is_send,tur FROM lectura ORDER BY timestamp,id").fetchall()
    detalle = []
    por_lote = Counter()
    for ident, fecha, llave, enviado, tur in datos:
        if not llave:
            continue
        lote = str(UUID(llave))
        historial = lotes[lote]
        por_lote[lote] += 1
        if bool(enviado) != (historial[-1][0]["local_status_updated"] == "True"):
            raise ValueError("El estado de SQLite no coincide con el CSV")
        t = datetime.fromisoformat(fecha)
        ack = cierre = None
        for r, c in historial:
            espera = (datetime.fromisoformat(c["envio_virtual"]) - t).total_seconds() * 1000
            if ack is None and (r["event_type"] == "SIMULATED_ACK_LOSS" or r["local_status_updated"] == "True"):
                ack = round(espera + float(r["http_latency_ms"]), 3)
            if r["local_status_updated"] == "True":
                cierre = round(espera + float(c["duracion_intento_ms"]), 3)
        detalle.append(dict(lectura_id=ident, fecha_ajustada=fecha, lote_id=lote,
                            escenario=historial[0][0]["experimental_scenario"], tur_ntu=tur,
                            primer_ack_modelado_ms=ack, cierre_local_modelado_ms=cierre))
    if any(por_lote[k] != int(v[0][0]["record_count"]) for k, v in lotes.items()):
        raise ValueError("Diferencia entre SQLite y los conteos de los lotes")
    informe = analyze(carpeta)
    informe.update(
        modo="API_REAL", registros_sqlite=len(datos), pendientes_sqlite=sum(not d[3] for d in datos),
        http=Counter(r["http_status_code"] for r in intentos if r["http_status_code"]),
        errores=Counter(r["error_message"] for r in intentos if r["error_message"]),
        latencia_http_ms=stats(float(r["http_latency_ms"]) for r in intentos if r["http_latency_ms"]),
        latencia_por_evento_ms={k: stats(v) for k, v in latencias.items()},
        recuperacion_acelerada_ms={k: stats(v) for k, v in recuperaciones.items()},
        recuperacion_virtual_s=stats(float(c["recuperacion_virtual_s"]) for c in ciclos if c["recuperacion_virtual_s"]),
        primer_ack_modelado_ms=stats(d["primer_ack_modelado_ms"] for d in detalle if d["primer_ack_modelado_ms"] is not None),
        cierre_local_modelado_ms=stats(d["cierre_local_modelado_ms"] for d in detalle if d["cierre_local_modelado_ms"] is not None),
        turbidez_sqlite_ntu=stats(d[4] for d in datos if d[4] is not None),
        ceros_sqlite=sum(d[4] == 0 for d in datos),
        tamano_lote=stats(por_lote.values()))
    return informe, detalle


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("carpeta", type=Path)
    carpeta = parser.parse_args().carpeta
    informe, detalle = calcular(carpeta)
    salida = carpeta / datetime.now().strftime("analisis_%Y%m%d_%H%M%S_%f")
    salida.mkdir()
    with (salida / "metricas.json").open("x", encoding="utf8") as f:
        json.dump(informe, f, indent=2, allow_nan=False)
    with (salida / "mediciones.csv").open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=detalle[0].keys())
        writer.writeheader()
        writer.writerows(detalle)
    print(salida)
