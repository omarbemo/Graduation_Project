import unittest
from unittest.mock import patch

import estimate_saving_tool as base
from estimate_from_metrics_tool import cpu_profile
import json
from tempfile import TemporaryDirectory
from pathlib import Path
from run_example import proposed_inventory, RESIZES


class Estimates(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.inputs = dict(original_path="example/resources.json", cost_breakdown_path="example/model_bill.csv")
        self.original = json.loads(Path(self.inputs["original_path"]).read_text())
        self.removed = str(Path(temp.name) / "empty.json")
        self.resized = str(Path(temp.name) / "modified.json")
        Path(self.removed).write_text('{"resources":[]}')
        Path(self.resized).write_text(json.dumps(proposed_inventory(self.original, RESIZES)))

    def test_complete_inventory(self):
        self.original["resources"].append({"id": "other", "tags": {"env": "dev"}})
        result = proposed_inventory(self.original, RESIZES)
        vm = result["resources"][0]
        self.assertEqual(vm["vmSize"], "Standard_D2s_v5")
        self.assertEqual(vm["properties"]["hardwareProfile"]["vmSize"], vm["vmSize"])
        vm["vmSize"] = vm["properties"]["hardwareProfile"]["vmSize"] = "Standard_D4s_v5"
        self.assertEqual(result, self.original)
        self.assertEqual(proposed_inventory(self.original, {}), self.original)

    def test_separate_files(self):
        metrics = json.loads(Path("example/metrics.json").read_text())
        self.assertEqual(set(metrics), {"metrics"})
        self.assertEqual(set(self.original), {"resources"})
        combined = {**self.original, **metrics}
        self.assertEqual(proposed_inventory(combined, {}), self.original)
        self.assertEqual(metrics["metrics"][0]["resourceId"], self.original["resources"][0]["id"])

    def test_summary(self):
        self.assertEqual(cpu_profile("example/metrics.json", None), (10800, 20, 30, None))

    def test_wrong_resource(self):
        with self.assertRaises(ValueError):
            cpu_profile("example/metrics.json", "/unrelated")

    @patch.object(base, "vm_hourly", side_effect=[.192, .096])
    @patch.object(base, "function_unit_price", side_effect=lambda region, plan, meter, currency:
                  .000026 if meter == "Execution Time" else .0000004)
    def test_comparison(self, *_):
        metrics = {"web-vm-01": dict(metrics_path="example/metrics.json", vm_vcpus=4)}
        result = {
            "resize": base.estimate_saving_tool.invoke(dict(self.inputs, modified_path=self.resized)),
            "functions": base.estimate_saving_tool.invoke(dict(self.inputs, modified_path=self.removed,
                                                               vm_metrics=metrics)),
        }
        self.assertEqual(result["resize"]["projected_monthly_total"], 70.08)
        self.assertEqual(result["functions"]["saving_range"], [-132.55, 60.24])
        self.assertEqual(result["functions"]["projected_monthly_total"], 272.71)

    @patch.object(base, "function_unit_price", side_effect=LookupError("missing"))
    def test_missing_replacement_price(self, _):
        with self.assertRaisesRegex(ValueError, "pricing"):
            base.estimate_saving_tool.invoke(dict(
                original_path="example/resources.json", modified_path=self.removed,
                cost_breakdown_path="example/model_bill.csv",
                function_replacements={"web-vm-01": dict(executions_per_month=500000,
                    avg_duration_seconds=1, memory_mb=2048)}))

    def test_missing_bill_match(self):
        bill = Path(self.resized).with_suffix(".csv")
        bill.write_text("ResourceId,CostUSD\n/unrelated,10\n")
        with self.assertRaisesRegex(ValueError, "missing bill"):
            base.estimate_saving_tool.invoke(dict(
                original_path="example/resources.json", modified_path=self.resized,
                cost_breakdown_path=str(bill)))

    def test_legacy_csv(self):
        metrics = Path(self.resized).with_suffix(".csv")
        metrics.write_text("timestamp,cpu_percent\n2026-12-07T07:00:00Z,10\n2026-12-07T08:00:00Z,20\n")
        self.assertEqual(cpu_profile(str(metrics), None)[0], 7200)
