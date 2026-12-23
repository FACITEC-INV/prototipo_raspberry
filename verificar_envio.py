"""Envío manual sin adquisición ni simulaciones, con copia previa de SQLite."""
import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import experimental as exp
from conf_service import cargar_config
from db_service import db, Lectura, obtener_lote_pendiente, crear_lote_pendiente, contar_pendientes
from sync_service import payload_lote


def mostrar(obj, nivel=0):
    if not isinstance(obj, dict) or nivel > 3:
        return type(obj).__name__
    salida = {}
    for k, v in obj.items():
        if not re.fullmatch(r"[a-zA-Z_]{1,40}", k) or re.search("token|auth|pass|secret|key", k, re.I):
            continue
        if isinstance(v, str):
            v = re.sub(r"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", "UUID", v)
        if isinstance(v, (bool, int)) or v is None:
            salida[k] = v
        elif isinstance(v, str) and re.fullmatch(r"[a-zA-ZáéíóúñÁÉÍÓÚÑü 0-9:;.,¡!()_-]{1,300}", v) and re.search(r"lote|lectura|almacen|registr|duplic|guard|insert|batch|stored|dato|proces|recib|éxito|correct|exist|UUID", v, re.I) and not re.search("token|bearer|pass|secret|clave|contrase|[a-zA-Z0-9_-]{24}", v, re.I):
            salida[k] = v
        else:
            salida[k] = mostrar(v, nivel+1)
    return salida


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nuevos", type=int, default=0, help="Procesar hasta N lotes aún sin asignar")
    args = parser.parse_args()
    config = cargar_config()
    if not config["base_url"].startswith("https://") or not config["experimental"]["enabled"]:
        raise SystemExit("Requiere HTTPS y registro experimental.")
    folder = Path(config["experimental"]["directory"]) / datetime.now().strftime("manual_%Y%m%d_%H%M%S_%f")
    folder.mkdir(parents=True)
    config["experimental"]["directory"] = str(folder)
    with sqlite3.connect(folder / "respaldo.db") as dest:
        db.connection().backup(dest)
    print(folder, "Pendientes:", contar_pendientes(), flush=True)
    exp.start(config)
    original = exp.parse_ack

    def inspeccionar(response, batch):
        try:
            print("HTTP", response.status_code, mostrar(response.json()), flush=True)
        except ValueError:
            print("Respuesta no JSON")
        return original(response, batch)

    exp.parse_ack = inspeccionar
    try:
        for _ in range(args.nuevos or 1):
            batch, rows = crear_lote_pendiente(limite=1000) if args.nuevos else obtener_lote_pendiente()
            if not rows:
                break
            print(batch, len(rows), flush=True)
            exp.send(config, batch, rows, payload_lote(config["dispositivo_id"], batch, rows),
                     existing=not args.nuevos, final=True)
            if Lectura.select().where((Lectura.lote_id == batch) & (Lectura.is_send == False)).exists():
                print("Lote pendiente. Se detiene este envío.")
                break
    finally:
        exp.parse_ack = original
        exp.stop()
        print("Pendientes:", contar_pendientes())


if __name__ == "__main__":
    main()
