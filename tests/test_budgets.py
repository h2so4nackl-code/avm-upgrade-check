import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_upgrade import run
from upgrade_check import collect_fuel

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "upgrade_check.py"
ROW = {"code_hash": "a"*64, "entrypoint":"init", "input_bytes":2,
       "input_sha256":"b"*64, "result":"ok", "vm_status":0,
       "fuel_budget":100, "output_cap":32, "fuel_used":48}


class BudgetCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.baseline = run("0.6.7")
        self.candidate = run("0.6.8")
        for r in (self.baseline, self.candidate):
            r["fuel"] = [copy.deepcopy(ROW)]
            r["calls"][1]["charged_shells"] = 0

    def cli(self, *args):
        before, after = self.root/"before.json", self.root/"after.json"
        before.write_text(json.dumps(self.baseline))
        after.write_text(json.dumps(self.candidate))
        out = self.root/"compare"
        proc = subprocess.run([sys.executable,str(SCRIPT),"compare",str(before),str(after),
                               "--out",str(out),*args],capture_output=True,text=True,timeout=10)
        report = out/"comparison.json"
        return proc, json.loads(report.read_bytes()) if report.exists() else None

    def test_strict_budget_rejects_growth_per_position(self):
        self.candidate["fuel"][0]["fuel_used"] += 1
        self.candidate["calls"][1]["charged_shells"] += 2
        proc, report = self.cli("--max-fuel-growth","0","--max-charge-growth","1")
        self.assertEqual(proc.returncode,1,proc.stderr)
        self.assertEqual(report["verdict"],"FAIL")
        self.assertEqual(report["metric_budgets"]["fuel"]["violations"],[{"invocation":1,"delta":1}])
        self.assertEqual(report["metric_budgets"]["charged_shells"]["violations"],[{"call":2,"delta":2}])

    def test_incomplete_or_different_inputs_are_inconclusive(self):
        self.candidate["fuel"][0]["input_sha256"] = "c"*64
        self.candidate["calls"][0]["charged_shells"] = None
        proc, report = self.cli("--max-fuel-growth","0","--max-charge-growth","0")
        self.assertEqual(proc.returncode,2,proc.stderr)
        self.assertEqual(report["verdict"],"INCONCLUSIVE")
        self.assertEqual(report["metric_budgets"]["fuel"]["eligible"],0)
        self.assertEqual(report["metric_budgets"]["charged_shells"]["eligible"],1)
        self.assertEqual(report["metric_budgets"]["charged_shells"]["observed_per_run"],2)

    def test_clean_metrics_pass_and_changes_are_not_masked_by_missing_coverage(self):
        proc, report = self.cli("--max-fuel-growth","0","--max-charge-growth","0")
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(report["metric_budgets"]["fuel"]["verdict"],"PASS")
        self.assertEqual(report["metric_budgets"]["charged_shells"]["verdict"],"PASS")
        self.candidate["fuel"] = None
        self.candidate["calls"][0]["status_code"] = 421
        proc, report = self.cli("--max-fuel-growth","0")
        self.assertEqual(proc.returncode,1,proc.stderr)
        self.assertEqual(report["metric_budgets"]["fuel"]["verdict"],"INCONCLUSIVE")

    def test_bad_limit_refused(self):
        proc, report = self.cli("--max-fuel-growth","-1")
        self.assertEqual(proc.returncode,2,proc.stderr)
        self.assertIsNone(report)

    def test_report_with_duplicate_metrics_is_refused_by_cli(self):
        before, after = self.root/"before.json", self.root/"after.json"
        before.write_text(json.dumps(self.baseline))
        after.write_text(json.dumps(self.candidate).replace('"fuel_used": 48',
                                                            '"fuel_used": 99, "fuel_used": 48'))
        proc = subprocess.run([sys.executable,str(SCRIPT),"compare",str(before),str(after),
                               "--max-fuel-growth","0","--out",str(self.root/"duplicate")],
                              capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode,2)
        self.assertIn("duplicate JSON field",proc.stderr)
        self.assertFalse((self.root/"duplicate").exists())

    def test_instrumented_capture_refuses_changed_journey_even_when_it_passed(self):
        def simulate(argv, cwd, log, env):
            journey = {"status":"PASS", "accounting":{"paid":0,"received":2,"pending":0},
                       "journal":[{"operation":"call","options":{"method":"wallet.send"},
                                   "exit_code":0,"result":{"status":"ok"}}]}
            Path(argv[-1]).write_text(json.dumps(journey))
            return 0
        with patch("upgrade_check.command", side_effect=simulate), self.assertRaisesRegex(ValueError,"changed accounting"):
            collect_fuel(self.root,self.root,self.root,self.baseline)
