"""Instrumentación opcional de M2. Un proceso, varios hilos."""
import csv
import json
import math
import random
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from peewee import BooleanField, IntegerField, TextField, UUIDField

from auth_service import request_con_jwt
from db_service import BaseModel, actualizar_enviados, db
from logs_service import log

SYNC = "experimental_sync.csv"
RAW = "experimental_turbidity_raw.csv"
FIELDS = {
    SYNC: """timestamp device_id batch_id attempt_number record_count experimental_scenario
        event_type simulated_failure real_failure first_measurement_timestamp last_measurement_timestamp
        request_start_timestamp response_timestamp http_latency_ms http_status_code server_response
        already_stored local_status_updated synchronization_delay_ms recovery_time_ms error_message
        first_failure delay_reference last_measurement_delay_ms http_history""".split(),
    RAW: """timestamp device_id turbidity_raw voltage adc_value raw_serial_frame parsing_status
        stored_turbidity""".split(),
}
active = closing = False
_lock = threading.Lock()


class Trial(BaseModel):
    batch = UUIDField(primary_key=True)
    scenario = TextField()
    attempts = IntegerField(default=0)
    failed_at = TextField(null=True)
    failure = TextField(null=True)
    confirmed = BooleanField(default=False)


def now():
    return datetime.now(timezone.utc).isoformat()


def start(config):
    global active, closing, directory, device, weights, seed, initial_normal_batches
    opt = config.get("experimental", {})
    if opt.get("enabled") is not True:
        return
    initial_normal_batches = opt.get("initial_normal_batches", 0)
    if type(initial_normal_batches) is not int or initial_normal_batches < 0:
        raise ValueError("initial_normal_batches debe ser un entero no negativo")
    weights = [opt[k] for k in ("connection_failure_pct", "ack_loss_pct", "normal_pct")]
    if (any(type(w) not in (int, float) or not 0 <= w <= 100 for w in weights)
            or not math.isclose(sum(weights), 100, rel_tol=0, abs_tol=1e-9)):
        raise ValueError("Porcentajes experimentales inválidos, deben sumar 100")
    seed = opt["seed"]
    if type(seed) is not int:
        raise ValueError("La semilla debe ser entera")
    device = config["dispositivo_id"]
    directory = Path(opt["directory"])
    directory.mkdir(parents=True, exist_ok=True)
    for name, fields in FIELDS.items():
        with (directory / name).open("a+", encoding="utf8", newline="") as f:
            if not f.tell():
                csv.writer(f).writerow(fields)
            else:
                f.seek(0)
                if next(csv.reader(f)) != fields:
                    raise ValueError(f"Cabecera incompatible en {name}")
    db.create_tables([Trial])
    closing = False
    active = True
    event("START", weights=weights, seed=seed, directory=str(directory),
          initial_normal_batches=initial_normal_batches, initial_assigned=initial_count(),
          previous_batches=randomized_count(),
          acquisition_seconds=config.get("intervalo_lectura_seg"),
          sync_minutes=config.get("intervalo_actualizacion_min"))


def stop():
    global active
    event("STOP")
    active = False


def write(name, row):
    try:
        with _lock, (directory / name).open("a", encoding="utf8", newline="") as f:
            if name in FIELDS:
                csv.DictWriter(f, FIELDS[name]).writerow(row)
            else:
                f.write(json.dumps(row, default=str) + "\n")
    except Exception as exc:
        log.error("[EXP] Error de escritura %s %s", name, type(exc).__name__)


def event(kind, batch=None, **details):
    if active:
        write("experimental_events.log", dict(timestamp=now(), device_id=device,
                                             event=kind, batch_id=batch, **details))


class CapturaSerial:
    """Asocia el voltaje con la siguiente línea de turbidez del mismo puerto."""

    def __init__(self):
        self.voltaje = None

    def recibir(self, frames, data):
        linea = data.strip()
        if not linea:
            return
        anterior, self.voltaje = self.voltaje, None
        match = re.fullmatch(rb"Voltaje\s*\(V\)\s*:\s*([+-]?\d+(?:\.\d+)?)", linea, re.I)
        if match:
            self.voltaje = match.group(1).decode("ascii")
            return
        capture(frames, data, anterior)


def capture(frames, data, voltage=None):
    frame = data.decode("utf8", errors="backslashreplace")
    if not frame.strip().lower().startswith("turbidez"):
        return
    if re.search(r"(?i)authorization|bearer|token|password|secret|api[_-]?key|eyJ[\w-]*\.", frame):
        frame = "Turbidez (NTU): [REDACTED]"
    raw = frame.partition(":")[2].strip()
    value = re.split(r"[,;]", raw, maxsplit=1)[0].strip()
    row = dict(timestamp=now(), device_id=device, raw_serial_frame=frame,
               turbidity_raw=value, voltage=voltage, parsing_status="INVALID")
    for key, val in re.findall(r"[,;]\s*(voltage|adc_value)\s*[:=]\s*([^;,]*)", raw):
        row[key] = val.strip()
    if (re.fullmatch(r"-?\d+\.?\d*", value) and math.isfinite(float(value))
            and frame.partition(":")[0].strip() == "Turbidez (NTU)"):
        row["parsing_status"] = "OK"
    frames.append(row)


def flush_frames(frames, stored):
    # Sólo el último valor aceptado por el parser habitual llega a SQLite.
    for row in reversed(frames):
        if re.match(r"Turbidez \(NTU\)\s*:\s*-?\d", row["raw_serial_frame"].strip()):
            row["stored_turbidity"] = stored
            break
    for row in frames:
        write(RAW, row)
    frames.clear()


def initial_count():
    return Trial.select().where(Trial.scenario == "INITIAL_NORMAL").count()


def randomized_count():
    return Trial.select().where(Trial.scenario.not_in(["PREEXISTING", "FINAL", "INITIAL_NORMAL"])).count()


def reserve(batch, existing, final=False):
    with db.atomic("IMMEDIATE"):
        trial = Trial.get_or_none(Trial.batch == batch)
        if trial is None:
            # Un lote heredado pudo haberse transmitido antes de activar el modo.
            if existing:
                scenario = "PREEXISTING"
            elif final:
                scenario = "FINAL"
            elif initial_normal_batches and initial_count() < initial_normal_batches:
                scenario = "INITIAL_NORMAL"
            else:
                index = randomized_count()
                scenario = random.Random(f"{seed}:{index}").choices(
                    ["CONNECTION_FAILURE", "ACK_LOSS", "NORMAL"], weights=weights)[0]
            trial = Trial.create(batch=batch, scenario=scenario)
        trial.attempts += 1
        trial.save()
    return trial


def parse_ack(response, batch):
    """Sólo conservar campos conocidos y tipados de la respuesta."""
    try:
        body = response.json()
    except ValueError:
        return {}, "NON_JSON"
    if not isinstance(body, dict):
        return {}, "INVALID_JSON"
    safe = {}
    if body.get("response") == "LOTE_GUARDADO":
        safe["response"] = "LOTE_GUARDADO"
    error = ""
    for obj in (body, body.get("response")):
        if not isinstance(obj, dict):
            continue
        if "loteId" in obj:
            if str(obj["loteId"]) != str(batch):
                error = "BATCH_MISMATCH"
            else:
                safe["loteId"] = str(batch)
        for key in ("alreadyStored", "already_stored", "yaAlmacenado"):
            if key in obj:
                flag = obj[key]
                if type(flag) is not bool or safe.get("already_stored", flag) != flag:
                    error = "INVALID_DUPLICATE_FLAG"
                else:
                    safe["already_stored"] = flag
        for key in ("storedAt", "stored_at", "fechaAlmacenamiento"):
            if isinstance(obj.get(key), str):
                try:
                    stamp = datetime.fromisoformat(obj[key].replace("Z", "+00:00"))
                    if stamp.tzinfo:
                        safe["stored_at"] = stamp.isoformat()
                except ValueError:
                    pass
    if type(body.get("success")) is bool:
        safe["success"] = body["success"]
    if response.status_code not in (200, 201):
        error = "HTTP_STATUS"
    elif body.get("success") is not True:
        error = "NO_SUCCESS"
    return safe, error


def transmit(config, payload, trial, row, *, local_ack=None, replay=False):
    history = []

    def measure(request, *args, **kwargs):
        row.update(request_start_timestamp=now(), response_timestamp=None,
                   http_latency_ms=None, http_status_code=None)
        start_time = time.perf_counter()
        response = request(*args, **kwargs)
        elapsed = (time.perf_counter() - start_time) * 1000
        row.update(response_timestamp=now(), http_latency_ms=round(elapsed, 3),
                   http_status_code=response.status_code)
        history.append([response.status_code, row["http_latency_ms"]])
        row["http_history"] = json.dumps(history)
        return response

    if local_ack is not None:
        response = local_ack(payload)
    else:
        response = request_con_jwt("POST", config["base_url"] + config["url_envio"],
                                   json=payload, headers={"Content-Type": "application/json"},
                                   timeout=(10, 60), reintentar_401=True, medir=measure)
    if response is None:
        return "NO_TOKEN"
    safe, error = parse_ack(response, trial.batch)
    row.update(server_response=json.dumps(safe), already_stored=safe.get("already_stored"))
    if error:
        return error
    if local_ack is None:
        reference = safe.get("stored_at", row["response_timestamp"])
        row["delay_reference"] = "stored_at" if "stored_at" in safe else "response"
        if replay:
            row["delay_reference"] = "historical_to_" + row["delay_reference"]
        for field, key in [("first", "synchronization_delay_ms"), ("last", "last_measurement_delay_ms")]:
            delta = datetime.fromisoformat(reference) - datetime.fromisoformat(row[field + "_measurement_timestamp"])
            row[key] = round(delta.total_seconds() * 1000, 3)
    if (trial.confirmed and row["already_stored"] is not True
            and safe.get("response") != "LOTE_GUARDADO"):
        return "DUPLICATE_NOT_CONFIRMED"
    trial.confirmed = True
    trial.save(only=[Trial.confirmed])
    return ""


def send(config, batch, readings, payload, existing=False, final=False, *, replay=False, local_ack=None):
    trial = reserve(batch, existing, final)
    first = trial.attempts == 1
    scenario = trial.scenario
    if first and scenario == "INITIAL_NORMAL":
        log.info("[EXP] Lote inicial %d/%d sin simulación: %s", initial_count(), initial_normal_batches, batch)
    event(("RESUME" if existing else "CREATE") if first else "RETRY", batch,
          attempt=trial.attempts, scenario=scenario)
    row = dict(timestamp=now(), device_id=device, batch_id=batch, attempt_number=trial.attempts,
               record_count=len(readings), experimental_scenario=scenario,
               first_measurement_timestamp=readings[0]["timestamp"].astimezone().isoformat(),
               last_measurement_timestamp=readings[-1]["timestamp"].astimezone().isoformat(),
               local_status_updated=False, event_type="REAL_FAILURE")
    try:
        if not final and first and scenario == "CONNECTION_FAILURE":
            row["event_type"] = "SIMULATED_CONNECTION_FAILURE"
        else:
            error = transmit(config, payload, trial, row, local_ack=local_ack, replay=replay)
            if error:
                row["error_message"] = error
            elif not final and first and scenario == "ACK_LOSS":
                row["event_type"] = "SIMULATED_ACK_LOSS"
            else:
                with db.atomic():
                    if actualizar_enviados([r["id"] for r in readings]) != len(readings):
                        raise RuntimeError("SQLite")
                row["local_status_updated"] = True
                if row["already_stored"] is True:
                    row["event_type"] = "DUPLICATE_BATCH_ACK"
                else:
                    row["event_type"] = "SUCCESS" if first else "RECOVERY_SUCCESS"
    except Exception as exc:
        row["error_message"] = type(exc).__name__
    kind = row["event_type"]
    row.update(simulated_failure=kind.startswith("SIMULATED_"), real_failure=kind == "REAL_FAILURE")
    if not row["local_status_updated"] and not trial.failed_at:
        trial.failed_at, trial.failure = row["timestamp"], kind
    elif row["local_status_updated"] and trial.failed_at:
        if local_ack is None:
            delta = datetime.now(timezone.utc) - datetime.fromisoformat(trial.failed_at)
            row["recovery_time_ms"] = round(delta.total_seconds() * 1000, 3)
        event("RECOVERED", batch, first_failure=trial.failure)
    row["first_failure"] = trial.failure
    try:
        trial.save()
    finally:
        write(SYNC, row)
        event(kind, batch, attempt=trial.attempts, error=row.get("error_message"),
              already_stored=row.get("already_stored"))
    return row
