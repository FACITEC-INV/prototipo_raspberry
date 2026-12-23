"""Resumen reproducible de los registros de M2, sólo con la biblioteca estándar."""
import argparse
import csv
import json
import math
import statistics as st
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


def stats(values):
    data = sorted(values)
    if not data:
        return {"n": 0}
    i = (len(data) - 1) * .95
    lo = int(i)
    return dict(n=len(data), mean=st.mean(data), median=st.median(data),
                sd=st.stdev(data) if len(data) > 1 else None,
                min=data[0], max=data[-1],
                p95=data[lo] + (i - lo) * (data[math.ceil(i)] - data[lo]))


def rows(folder, name):
    with (folder / name).open(encoding="utf8", newline="") as f:
        yield from csv.DictReader(f)


def rates(counts, total):
    return {k: dict(n=v, pct=100 * v / total if total else None) for k, v in counts.items()}


def analyze(folder):
    events = Counter(dict.fromkeys([
        "SUCCESS", "REAL_FAILURE", "SIMULATED_CONNECTION_FAILURE", "SIMULATED_ACK_LOSS",
        "RECOVERY_SUCCESS", "DUPLICATE_BATCH_ACK", "retries", "normal_success"], 0))
    batches = {}
    recovered, duplicates, complete = set(), set(), set()
    latency = defaultdict(list, {k: [] for k in ["NORMAL", "ACK_LOSS", "CONNECTION_FAILURE"]})
    recovery = {k: [] for k in ["REAL_FAILURE", "SIMULATED_CONNECTION_FAILURE", "SIMULATED_ACK_LOSS"]}
    phases = defaultdict(list)
    attempts = 0
    for row in rows(folder, "experimental_sync.csv"):
        attempts += 1
        key = row["device_id"], row["batch_id"]
        scenario = row["experimental_scenario"]
        batches.setdefault(key, (int(row["record_count"]), scenario))
        kind = row["event_type"]
        retry = int(row["attempt_number"]) > 1
        events[kind] += 1
        events["retries"] += retry
        events["normal_success"] += scenario in ("NORMAL", "INITIAL_NORMAL") and kind == "SUCCESS"
        if row["local_status_updated"] == "True":
            complete.add(key)
            if retry:
                recovered.add(key)
        if row["already_stored"] == "True":
            duplicates.add(key)
        if row["http_latency_ms"]:
            ms = float(row["http_latency_ms"])
            latency[scenario].append(ms)
            phases[scenario + ("_retry" if retry else "_initial")].append(ms)
        if row["recovery_time_ms"]:
            recovery[row["first_failure"]].append(float(row["recovery_time_ms"]))

    readings = invalid = 0
    sensors = {"turbidity_raw": [], "voltage": [], "adc_value": []}
    raw_file = "experimental_turbidity_raw.csv"
    raw_available = (folder / raw_file).is_file()
    raw_rows = rows(folder, raw_file) if raw_available else ()
    for row in raw_rows:
        readings += 1
        for field, values in sensors.items():
            try:
                value = float(row[field])
            except (TypeError, ValueError):
                value = math.nan
            if not math.isfinite(value) or (field == "turbidity_raw" and row["parsing_status"] != "OK"):
                invalid += field == "turbidity_raw"
            else:
                values.append(value)
    tur = sensors["turbidity_raw"]
    n = len(batches)
    return dict(batches=n, attempts=attempts, measurements=sum(v[0] for v in batches.values()),
                per_attempt=rates(events, attempts),
                per_batch=rates(dict(recovered=len(recovered), duplicates=len(duplicates),
                                     pending=n-len(complete)), n),
                scenarios=rates(Counter(v[1] for v in batches.values()), n),
                latency_ms={k: stats(v) for k, v in latency.items()},
                latency_by_phase_ms={k: stats(v) for k, v in phases.items()},
                recovery_ms={k: stats(v) for k, v in recovery.items()},
                raw_turbidity_status=("available" if readings else "empty" if raw_available else "missing"),
                readings=readings if raw_available else None,
                invalid=invalid if raw_available else None,
                zeros=tur.count(0) if raw_available else None,
                negatives=sum(x < 0 for x in tur) if raw_available else None,
                sensors={k: stats(v) for k, v in sensors.items()} if raw_available else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    folder = parser.parse_args().directory
    report = analyze(folder)
    output = folder / datetime.now().strftime("resumen_%Y%m%d_%H%M%S_%f.json")
    with output.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2, allow_nan=False)
    print(output)
