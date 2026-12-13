import unittest
import sys
import json
import tempfile
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.simulator.catalog import MACHINES, MACHINE_RECORDS, get_machine, get_machine_by_code, get_machine_by_telemetry_key, load_machine_master
from app.simulator.engine import Simulator

class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.sim=Simulator(); self.mid="MCH-001"; self.sim.states[self.mid]["running"]=True
    def test_canonical_master_and_lookup_indexes(self):
        self.assertEqual(len(MACHINES),40)
        self.assertEqual(len(MACHINE_RECORDS),40)
        self.assertEqual(MACHINES["MCH-001"]["display_name"],"5-Axis-01 – Mazak VARIAXIS C-600")
        self.assertIs(get_machine("MCH-001"),MACHINES["MCH-001"])
        self.assertIs(get_machine_by_code("CNC-5AX-001"),MACHINES["MCH-001"])
        self.assertIs(get_machine_by_telemetry_key("telemetry_cnc_5ax_001"),MACHINES["MCH-001"])
        self.assertEqual(len({m["machine_id"] for m in MACHINE_RECORDS}),len(MACHINE_RECORDS))
        self.assertEqual(len({m["machine_code"] for m in MACHINE_RECORDS}),len(MACHINE_RECORDS))
        self.assertEqual(len({m["telemetry_key"] for m in MACHINE_RECORDS}),len(MACHINE_RECORDS))
    def test_master_loader_rejects_duplicate_canonical_ids(self):
        source={"machineId":"MCH-X","machineCode":"CODE-X","displayName":"Machine X",
          "machineType":"CNC Test Machine","plant":"Plant X","shopFloor":"Floor X",
          "productionLine":"Line X","telemetryKey":"telemetry_x"}
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"machine-name.json"
            path.write_text(json.dumps([source,source]),encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError,"Duplicate machineId"):
                load_machine_master(path)
    @patch("app.simulator.engine.save_records")
    def test_seeded_run_replays_values_but_keeps_unique_ids_and_timestamps(self,save):
        from app.schemas.telemetry import TelemetryRecord
        first=Simulator(); second=Simulator()
        signatures=[]
        for simulator in (first,second):
            simulator.states[self.mid]["running"]=True
            simulator.set_seed(self.mid, 20261029)
            batch=[]
            for _ in range(12):
                batch.extend(simulator.generate(self.mid))
            for row in batch:
                TelemetryRecord.model_validate(row)
            signatures.append([(r["sensor_name"],r["sensor_unit"],r["sensor_value"],r["machine_status"],r["data_quality"],r["fault_mode"]) for r in batch])
        self.assertEqual(signatures[0],signatures[1])
        ids=[r["reading_id"] for r in batch]
        self.assertEqual(len(ids),len(set(ids)))
        self.assertTrue(all(r["timestamp"] for r in batch))

    @patch("app.simulator.engine.save_records")
    def test_distinct_seeds_change_training_values(self,save):
        values=[]
        for seed in (10,11):
            simulator=Simulator(); simulator.states[self.mid]["running"]=True
            simulator.set_seed(self.mid,seed)
            values.append([r["sensor_value"] for r in simulator.generate(self.mid) if r["sensor_name"]=="Temperature"])
        self.assertNotEqual(values[0],values[1])

    @patch("app.simulator.engine.save_records")
    def test_modeled_quality_and_cycle_performance_are_training_only(self, save):
        from app.schemas.telemetry import TelemetryRecord
        state = self.sim.states[self.mid]
        state["good_parts"] = 9
        state["scrap_parts"] = 1
        state["last_cycle_time"] = 432.0
        rows = self.sim._production_readings(self.mid, MACHINES[self.mid], state, "NORMAL", include_cycle=True)
        by_name = {row["sensor_name"]: row for row in rows}
        quality = by_name["Simulated Quality"]
        performance = by_name["Simulated Performance"]
        self.assertEqual((quality["sensor_value"], quality["sensor_unit"]), (90.0, "%"))
        self.assertEqual((quality["expected_min"], quality["expected_max"]), (0, 100))
        self.assertAlmostEqual(performance["sensor_value"], round(360.0 / 432.0 * 100, 2))
        self.assertEqual(performance["sensor_unit"], "%")
        for row in rows:
            TelemetryRecord.model_validate(row)
        state["good_parts"] = state["scrap_parts"] = 0
        state["last_cycle_time"] = None
        no_history = self.sim._production_readings(self.mid, MACHINES[self.mid], state, "NORMAL")
        self.assertIsNone(next(row["sensor_value"] for row in no_history if row["sensor_name"] == "Simulated Quality"))
        self.assertIsNone(next(row["sensor_value"] for row in no_history if row["sensor_name"] == "Simulated Performance"))


        a=self.sim.generate(self.mid); b=self.sim.generate(self.mid)
        self.assertIn("expected_min",a[0]); self.assertIn("reading_id",a[0])
        av=next(x["sensor_value"] for x in a if x["sensor_name"]=="Temperature"); bv=next(x["sensor_value"] for x in b if x["sensor_name"]=="Temperature")
        self.assertLess(abs(av-bv),3)
        self.assertTrue(all(row["machine_id"]==self.mid for row in a))
        self.assertTrue(all(row["machine_type"]==MACHINES[self.mid]["machine_type"] for row in a))
        self.assertTrue(all(row["production_line"]==MACHINES[self.mid]["production_line"] for row in a))
    @patch("app.simulator.engine.save_records")
    def test_derived_motor_power_matches_torque_and_rpm(self,save):
        rows=self.sim.generate(self.mid)
        torque=next(row for row in rows if row["sensor_name"]=="Torque")
        rpm=next(row for row in rows if row["sensor_name"]=="RPM")
        power=next(row for row in rows if row["sensor_name"]=="Motor Power")
        self.assertEqual(power["sensor_unit"],"kW")
        self.assertEqual(power["data_quality"],"GOOD")
        self.assertAlmostEqual(power["sensor_value"],round(torque["sensor_value"]*rpm["sensor_value"]/9549,2))
        self.assertLess(power["expected_min"],power["expected_max"])
        load=next(row for row in rows if row["sensor_name"]=="Motor Load")
        self.assertEqual(load["sensor_unit"],"%")
        self.assertEqual(load["data_quality"],"GOOD")
        self.assertAlmostEqual(load["sensor_value"],round((torque["sensor_value"]-20)/(150-20)*100,2))
        self.assertEqual((load["expected_min"],load["expected_max"]),(0,100))

    @patch("app.simulator.engine.save_records")
    def test_twelve_hour_shift_produces_120_parts_at_six_minute_cycles(self, save):
        self.sim.states[self.mid]["running"] = True
        first = self.sim.generate(self.mid, elapsed_seconds=359)
        state = self.sim.states[self.mid]
        self.assertEqual(state["good_parts"] + state["scrap_parts"], 0)
        self.assertIsNone(next(r["sensor_value"] for r in first if r["sensor_name"] == "Cycle Time"))
        self.sim.generate(self.mid, elapsed_seconds=1)
        self.assertEqual(state["good_parts"] + state["scrap_parts"], 1)
        self.sim.generate(self.mid, elapsed_seconds=3240)
        self.assertEqual(state["good_parts"] + state["scrap_parts"], 10)
        self.sim.generate(self.mid, elapsed_seconds=39600)
        self.assertEqual(state["good_parts"] + state["scrap_parts"], 120)
        self.assertEqual(state["last_cycle_time"], 360)

    @patch("app.simulator.engine.save_records")
    def test_factorypulse_supported_sensor_units_and_modeled_counters(self, save):
        simulator = Simulator()
        simulator.states[self.mid]["running"] = True
        rows = simulator.generate(self.mid, elapsed_seconds=360)
        by_name = {row["sensor_name"]: row for row in rows}
        expected_units = {"RPM":"RPM", "Temperature":"°C", "Motor Temperature":"°C",
            "Vibration":"mm/s", "Torque":"Nm", "Current":"A", "Voltage":"V",
            "Pressure":"bar", "Coolant Flow":"L/min", "Motor Power":"kW", "Motor Load":"%",
            "Good Parts":"parts", "Scrap Parts":"parts", "Shift Target":"parts",
            "Cycle Time":"s/cycle", "Target Cycle Time":"s/cycle",
            "Simulated Quality":"%", "Simulated Performance":"%"}
        self.assertTrue(set(expected_units).issubset(by_name))
        for name, unit in expected_units.items():
            with self.subTest(sensor=name):
                self.assertEqual(by_name[name]["sensor_unit"], unit)
                self.assertEqual(by_name[name]["machine_id"], self.mid)
                stamp = datetime.fromisoformat(by_name[name]["timestamp"])
                self.assertIsNotNone(stamp.tzinfo)
                self.assertIsNotNone(stamp.utcoffset())
        self.assertEqual(by_name["Good Parts"]["sensor_value"] + by_name["Scrap Parts"]["sensor_value"], 1)
        self.assertEqual(by_name["Shift Target"]["sensor_value"], 120)
        self.assertEqual(len({row["machine_status"] for row in rows}), 1)
        self.assertEqual(len({row["reading_id"] for row in rows}), len(rows))

    @patch("app.simulator.engine.random.random",return_value=0)
    @patch("app.simulator.engine.save_records")
    def test_unreliable_source_marks_derived_power_noisy(self,save,rand):
        self.sim.states[self.mid]["noise"]="HIGH"
        with patch("app.simulator.engine.random.choice",return_value="extreme"):
            rows=self.sim.generate(self.mid)
        torque=next(row for row in rows if row["sensor_name"]=="Torque")
        rpm=next(row for row in rows if row["sensor_name"]=="RPM")
        power=next(row for row in rows if row["sensor_name"]=="Motor Power")
        self.assertIsNone(power["sensor_value"])
        self.assertEqual(power["data_quality"],"NOISY")
        load=next(row for row in rows if row["sensor_name"]=="Motor Load")
        self.assertIsNone(load["sensor_value"])
        self.assertEqual(load["data_quality"],"NOISY")
        self.assertTrue(torque["data_quality"]!="GOOD" or rpm["data_quality"]!="GOOD")

    @patch("app.simulator.engine.event")
    @patch("app.simulator.engine.save_records")
    def test_fault_progression(self,save,event):
        self.sim.set_fault(self.mid,"Battery Overheating")
        a=next(x["sensor_value"] for x in self.sim.generate(self.mid) if x["sensor_name"]=="Temperature")
        b=next(x["sensor_value"] for x in self.sim.generate(self.mid) if x["sensor_name"]=="Temperature")
        self.assertGreater(b,a)
    @patch("app.simulator.engine.random.random",return_value=0)
    @patch("app.simulator.engine.save_records")
    def test_extreme_noise_is_preserved(self,save,rand):
        self.sim.states[self.mid]["noise"]="HIGH"
        with patch("app.simulator.engine.random.choice",return_value="extreme"): rows=self.sim.generate(self.mid)
        self.assertTrue(any(x["sensor_value"]==999999 and x["data_quality"]=="NOISY" for x in rows))
    @patch("app.simulator.engine.random.random",return_value=0)
    @patch("app.simulator.engine.save_records")
    def test_duplicate_and_invalid_noise_are_preserved(self,save,rand):
        self.sim.states[self.mid]["noise"]="HIGH"
        with patch("app.simulator.engine.random.choice",return_value="error"): rows=self.sim.generate(self.mid)
        self.assertTrue(any(x["sensor_value"]=="ERROR" for x in rows))
        self.assertLess(len({x["reading_id"] for x in rows}),len(rows))

    @patch("app.simulator.engine.event")
    @patch("app.simulator.engine.save_records")
    def test_reduced_performance_and_defect_modes_are_training_only(self, save, event):
        self.sim.set_production_mode(self.mid, "reduced_performance")
        self.assertEqual(self.sim.states[self.mid]["production_mode"], "reduced_performance")
        self.sim.states[self.mid]["cycle_remaining"] = 0
        rows = self.sim.generate(self.mid)
        cycle = next(r for r in rows if r["sensor_name"] == "Cycle Time")
        self.assertGreaterEqual(cycle["sensor_value"], 432.0)
        self.assertLessEqual(cycle["sensor_value"], 504.0)
        self.sim.set_production_mode(self.mid, "production_defects")
        self.assertEqual(self.sim.states[self.mid]["production_mode"], "production_defects")
        self.assertTrue(all("production_mode" not in r for r in rows))
        with self.assertRaises(ValueError):
            self.sim.set_production_mode(self.mid, "invented")

    @patch("app.simulator.engine.event")
    @patch("app.simulator.engine.save_records")
    def test_maintenance_emits_existing_contract_and_pauses_generation(self, save, event):
        from app.schemas.telemetry import TelemetryRecord
        self.sim.set_maintenance(self.mid, True)
        rows = self.sim.generate(self.mid, force_status="MAINTENANCE")
        self.assertTrue(rows)
        self.assertTrue(all(r["machine_status"] == "MAINTENANCE" for r in rows))
        for row in rows:
            TelemetryRecord.model_validate(row)
        good_before = self.sim.states[self.mid]["good_parts"]
        self.assertEqual(self.sim.generate(self.mid), [])
        self.assertEqual(self.sim.states[self.mid]["good_parts"], good_before)
        self.sim.set_maintenance(self.mid, False)
        rows = self.sim.generate(self.mid, force_status="IDLE")
        self.assertTrue(all(r["machine_status"] == "IDLE" for r in rows))

if __name__=="__main__": unittest.main()
