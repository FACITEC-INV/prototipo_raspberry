import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import app
import experimental as exp
import db_service as store
from analizar_experimento import analyze, rows
from sync_service import ejecuta_envio, enviar_restantes


class Diagnostico(unittest.TestCase):
    def test_ventanas_replica(self):
        from datetime import datetime, timedelta
        from replicar_envios import siguiente_lote
        base = datetime(2026, 12, 22, 8, 37, 17)
        datos = [{"timestamp": base + timedelta(seconds=s)} for s in (0, 119, 120, 360)]
        grupos = []
        cursor, reloj = 0, base
        while cursor < len(datos):
            reloj, filas = siguiente_lote(datos, cursor, reloj, timedelta(minutes=2))
            grupos.append((reloj, filas))
            cursor += len(filas)
        self.assertEqual([len(g) for _, g in grupos], [2, 1, 1])
        self.assertEqual([int((t-base).total_seconds()) for t, _ in grupos], [120, 240, 480])

    def test_pregunta(self):
        with patch("builtins.input", side_effect=["?", "Sí", "n"]):
            self.assertTrue(app.continuar_experimento())
            self.assertFalse(app.continuar_experimento())

    def test_plataforma_y_modo_experimental(self):
        with patch.object(app.os, "name", "nt"):
            for enabled in (False, True):
                self.assertFalse(app.usar_diagnostico({"experimental": {"enabled": enabled}}))
        with patch.object(app.os, "name", "posix"):
            self.assertFalse(app.usar_diagnostico({"experimental": {"enabled": True}}))
            self.assertTrue(app.usar_diagnostico({}))
            self.assertTrue(app.usar_diagnostico({"experimental": {"enabled": False}}))


def reply(status=200, **fields):
    r = Mock(status_code=status)
    r.json.return_value = dict(success=True, response=fields, token="SECRET")
    return r


class Experiment(unittest.TestCase):
    def test_resumen_sin_turbidez_cruda(self):
        self.start()
        store.guardar_lectura({"tur": 1})
        self.run_cycle()
        (self.folder / exp.RAW).unlink()
        resumen = analyze(self.folder)
        self.assertEqual(resumen["attempts"], 1)
        self.assertEqual(resumen["raw_turbidity_status"], "missing")
        self.assertIsNone(resumen["readings"])
        self.assertIsNone(resumen["zeros"])

    def test_reintento_ocupa_ciclo_completo(self):
        from datetime import datetime, timedelta
        from replicar_envios import ejecutar, aplicar_horario_virtual
        self.start(connection=100)
        base = datetime(2026, 12, 22, 8)
        for segundo in (0, 130, 250):
            store.guardar_lectura({"timestamp": base + timedelta(seconds=segundo), "tur": 2})
        self.assertTrue(ejecutar(self.config, self.folder, timedelta(minutes=2), False))
        aplicar_horario_virtual(self.folder)
        intentos = list(rows(self.folder, exp.SYNC))
        self.assertEqual([r["record_count"] for r in intentos], ["1", "1", "2", "2"])
        self.assertEqual([datetime.fromisoformat(r["timestamp"]).minute for r in intentos], [2, 4, 6, 8])
        self.assertEqual(intentos[0]["batch_id"], intentos[1]["batch_id"])
        self.assertNotEqual(intentos[1]["batch_id"], intentos[2]["batch_id"])
        self.http.assert_not_called()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = store.db
        original = self.db.database
        if not self.db.is_closed():
            self.db.close()
        self.db.init(str(self.folder / "test.db"))
        self.addCleanup(self.db.init, original)
        self.addCleanup(self.close)
        store.init_db()
        self.config = dict(base_url="http://test", url_envio="/add", dispositivo_id="M2",
                           device_token="SECRET")
        for target, value in [("auth_service.cargar_config", self.config),
                              ("requests.request", reply())]:
            p = patch(target, return_value=value)
            self.http = p.start()
            self.addCleanup(p.stop)
        self.addCleanup(exp.stop)

    def close(self):
        if not self.db.is_closed():
            self.db.close()

    def start(self, connection=0, ack=0, initial=0):
        self.config["experimental"] = dict(enabled=True, seed=42, directory=str(self.folder),
                                           connection_failure_pct=connection, ack_loss_pct=ack,
                                           normal_pct=100-connection-ack, initial_normal_batches=initial)
        exp.start(self.config)

    def run_cycle(self):
        ejecuta_envio(self.config)

    def history(self):
        return list(rows(self.folder, exp.SYNC))

    def test_iniciales_con_reintento_y_reinicio(self):
        self.start(connection=100, initial=2)
        store.guardar_lectura({"tur": 1})
        self.http.side_effect = [requests.Timeout(), reply(), reply()]
        self.run_cycle()
        self.run_cycle()
        exp.stop()
        self.close()
        self.start(connection=100, initial=2)
        for tur in (2, 3):
            store.guardar_lectura({"tur": tur})
            self.run_cycle()
        history = self.history()
        self.assertEqual([r["experimental_scenario"] for r in history],
                         ["INITIAL_NORMAL"] * 3 + ["CONNECTION_FAILURE"])
        self.assertEqual([r["event_type"] for r in history],
                         ["REAL_FAILURE", "RECOVERY_SUCCESS", "SUCCESS", "SIMULATED_CONNECTION_FAILURE"])
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(exp.randomized_count(), 1)

    def test_cierre_con_fallo(self):
        self.start(connection=100)
        viejo = store.guardar_lectura({"tur": 1})
        self.run_cycle()
        nuevo = store.guardar_lectura({"tur": 2})
        self.http.side_effect = [requests.Timeout(), reply()]
        self.assertEqual(enviar_restantes(self.config), 1)
        self.assertFalse(store.Lectura.get_by_id(viejo.id).is_send)
        self.assertTrue(store.Lectura.get_by_id(nuevo.id).is_send)
        self.assertEqual(self.history()[2]["experimental_scenario"], "FINAL")
        self.assertEqual(self.http.call_count, 2)

    def test_cierre_ack(self):
        self.start(ack=100)
        store.guardar_lectura({"tur": 1})
        self.run_cycle()
        self.http.return_value = reply(alreadyStored=True)
        self.assertEqual(enviar_restantes(self.config), 0)
        self.assertEqual(self.history()[-1]["event_type"], "DUPLICATE_BATCH_ACK")

    def test_lote_guardado_libera_cola(self):
        self.start(ack=100)
        confirmado = reply()
        confirmado.json.return_value = {"success": True, "response": "LOTE_GUARDADO"}
        self.http.return_value = confirmado
        primero = store.guardar_lectura({"tur": 1})
        self.run_cycle()
        self.assertFalse(store.Lectura.get_by_id(primero.id).is_send)
        segundo = store.guardar_lectura({"tur": 2})
        self.run_cycle()
        self.assertTrue(store.Lectura.get_by_id(primero.id).is_send)
        self.assertIsNone(store.Lectura.get_by_id(segundo.id).lote_id)
        self.run_cycle()
        inicial, recuperado, siguiente = self.history()
        self.assertEqual(inicial["batch_id"], recuperado["batch_id"])
        self.assertNotEqual(recuperado["batch_id"], siguiente["batch_id"])
        self.assertEqual(recuperado["event_type"], "RECOVERY_SUCCESS")
        self.assertEqual(recuperado["already_stored"], "")
        self.assertEqual(json.loads(recuperado["server_response"])["response"], "LOTE_GUARDADO")

    def test_ack_restart(self):
        self.start(ack=100)
        record = store.guardar_lectura({"tur": -1})
        self.run_cycle()
        self.assertFalse(store.Lectura.get_by_id(record.id).is_send)
        exp.stop()
        self.close()
        self.start(connection=100)
        new = store.guardar_lectura({"tur": 0})
        self.http.side_effect = [requests.Timeout(), reply(), reply(alreadyStored=True)]
        self.run_cycle()
        self.run_cycle()
        self.assertFalse(store.Lectura.get_by_id(record.id).is_send)
        self.run_cycle()
        self.assertTrue(store.Lectura.get_by_id(record.id).is_send)
        self.assertIsNone(store.Lectura.get_by_id(new.id).lote_id)
        self.assertEqual([c.kwargs["json"] for c in self.http.call_args_list],
                         [self.http.call_args.kwargs["json"]] * 4)
        self.assertEqual([r["event_type"] for r in self.history()],
                         ["SIMULATED_ACK_LOSS", "REAL_FAILURE", "REAL_FAILURE", "DUPLICATE_BATCH_ACK"])
        self.assertEqual(analyze(self.folder)["recovery_ms"]["SIMULATED_ACK_LOSS"]["n"], 1)
        for name in (exp.SYNC, "experimental_events.log"):
            self.assertNotIn("SECRET", (self.folder / name).read_text())

    def test_connection(self):
        self.start(connection=100)
        store.guardar_lectura({"tur": 1})
        self.run_cycle()
        self.http.assert_not_called()
        self.assertEqual(self.history()[0]["http_latency_ms"], "")
        self.run_cycle()
        self.assertEqual(self.history()[1]["event_type"], "RECOVERY_SUCCESS")
        summary = analyze(self.folder)
        self.assertEqual((summary["attempts"], summary["measurements"]), (2, 1))

    def test_failed_ack(self):
        self.start(ack=100)
        store.guardar_lectura({"tur": 1})
        bad = reply()
        bad.json.return_value = {"success": 1}
        self.http.side_effect = [reply(500), bad, reply(201, storedAt="2026-01-01T00:00:00Z")]
        for _ in range(3):
            self.run_cycle()
        self.assertEqual([r["event_type"] for r in self.history()],
                         ["REAL_FAILURE", "REAL_FAILURE", "RECOVERY_SUCCESS"])
        self.assertEqual(self.history()[-1]["delay_reference"], "stored_at")

    def test_normal_raw(self):
        self.start()
        frames = []
        for v in ("0", "-1", "-1", "bad", "9999;voltage=2.1;adc_value=500"):
            exp.capture(frames, f"Turbidez (NTU): {v}\r\n".encode())
        store.guardar_lectura({"tur": 9999})
        exp.flush_frames(frames, 9999)
        self.run_cycle()
        result = analyze(self.folder)
        self.assertEqual(result["per_attempt"]["normal_success"]["n"], 1)
        self.assertEqual((result["zeros"], result["negatives"], result["invalid"]), (1, 2, 1))
        self.assertEqual(result["sensors"]["adc_value"]["mean"], 500)

    def test_disabled(self):
        exp.start(self.config)
        store.guardar_lectura({"tur": 2})
        self.run_cycle()
        self.assertTrue(store.Lectura.get().is_send)
        self.assertFalse((self.folder / exp.SYNC).exists())

    def test_existing(self):
        store.guardar_lectura({"tur": 0})
        store.crear_lote_pendiente()
        self.start(connection=100)
        self.run_cycle()
        self.http.assert_called_once()
        self.assertEqual(self.history()[0]["experimental_scenario"], "PREEXISTING")

    def test_refresh_and_export(self):
        self.start()
        self.http.side_effect = [reply(401), reply(201)]
        store.guardar_lectura({"tur": 1})
        with patch("auth_service._renovar_token", return_value="SECRET"):
            self.run_cycle()
        row = self.history()[0]
        self.assertEqual([p[0] for p in json.loads(row["http_history"])], [401, 201])
        self.assertEqual(row["event_type"], "SUCCESS")
        subprocess.run([sys.executable, "analizar_experimento.py", self.folder],
                       capture_output=True, check=True)
        report = next(self.folder.glob("resumen_*.json"))
        self.assertEqual(json.loads(report.read_text())["attempts"], 1)

    def test_voltaje_arduino(self):
        from sensor_service import capturar_espera
        self.start()
        captura = exp.CapturaSerial()
        puerto = Mock(in_waiting=20)
        puerto.read.side_effect = [b"TDS(ppm): 246\r\nVoltaje (V): 4.18",
                                   b"77\r\r\nTurbidez (NTU): 45.8\r\nTurbidez (NTU): 0\n",
                                   b"Voltaje (V): 4.1900\n"]
        pendiente = b""
        for _ in range(3):
            pendiente = capturar_espera(puerto, pendiente, captura=captura)
        frames = []
        captura.recibir(frames, b"Turbidez (NTU): 37.4\n")
        captura.recibir(frames, b"Voltaje (V): 4.1000\n")
        captura.recibir(frames, b"Temperatura (C): 25.83\n")
        captura.recibir(frames, b"Turbidez (NTU): 0\n")
        exp.flush_frames(frames, 0)
        datos = list(rows(self.folder, exp.RAW))
        self.assertEqual([x["voltage"] for x in datos], ["4.1877", "", "4.1900", ""])
        self.assertEqual(datos[0]["turbidity_raw"], "45.8")
        self.assertEqual(analyze(self.folder)["sensors"]["voltage"]["n"], 2)

    def test_drain(self):
        from sensor_service import capturar_espera
        self.start()
        port = Mock(in_waiting=25)
        port.read.side_effect = [b"Turbidez (NTU): -", b"5\nTurbidez (NTU): error\n"]
        tail = capturar_espera(port, b"")
        capturar_espera(port, tail)
        self.assertEqual(analyze(self.folder)["readings"], 2)

    def test_project_config(self):
        from conf_service import cargar_config
        config = cargar_config()
        opt = config["experimental"]
        self.assertEqual(sum(opt[k] for k in ("connection_failure_pct", "ack_loss_pct", "normal_pct")), 100)

    def test_invalid(self):
        with self.assertRaises(ValueError):
            self.start(70, 40)
