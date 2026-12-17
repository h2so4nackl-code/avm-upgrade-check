import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "upgrade_check.py"


class PilotCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "output"
        self.runs = self.root / "runs"
        for project in ("revenue", "vesting"):
            for sdk in ("0.6.7", "0.6.8"):
                stem = f"{project}-{sdk}"
                folder = self.runs / stem
                folder.mkdir(parents=True)
                (folder / "run.json").write_bytes((ROOT / f"pilot-results/{stem}.json").read_bytes())

    def cli(self, *args):
        r = subprocess.run([sys.executable, str(APP), "compare-pilot", "--out", str(self.out), *args],
                           capture_output=True, timeout=30)
        return r.returncode, r.stdout, r.stderr

    def result(self):
        return json.loads((self.out / "pilot.json").read_text())

    def test_demo_covers_both_projects(self):
        code, _, _ = self.cli("--demo")
        self.assertEqual(code, 0)
        report = self.result()
        self.assertTrue(report["demo"])
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(set(report["projects"]), {"revenue", "vesting"})
        self.assertIn("provenance", report["scope"])
        expected = {p.stem: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in (ROOT / "pilot-results").glob("*.json")
                    if p.stem in {"revenue-0.6.7", "revenue-0.6.8", "vesting-0.6.7", "vesting-0.6.8"}}
        self.assertEqual(len(expected), 4)
        self.assertEqual(report["run_input_sha256"], expected)

    def test_strict_budget_demo_does_not_pass_without_exact_coverage(self):
        self.assertEqual(self.cli("--demo", "--max-fuel-growth", "0")[0], 2)
        self.assertEqual(self.result()["verdict"], "INCONCLUSIVE")

    def test_missing_project_and_real_failure_both_reported(self):
        (self.runs / "vesting-0.6.7" / "run.json").unlink()
        candidate = self.runs / "revenue-0.6.8" / "run.json"
        doc = json.loads(candidate.read_text())
        doc["status"] = "failed"
        candidate.write_text(json.dumps(doc))
        self.assertEqual(self.cli("--runs", str(self.runs))[0], 1)
        verdicts = {k: v["verdict"] for k, v in self.result()["projects"].items()}
        self.assertEqual(verdicts, {"revenue": "FAIL", "vesting": "INCONCLUSIVE"})

    def test_rejects_reversed_sdk_slot(self):
        before = self.runs / "revenue-0.6.7" / "run.json"
        after = self.runs / "revenue-0.6.8" / "run.json"
        a, b = before.read_bytes(), after.read_bytes()
        before.write_bytes(b)
        after.write_bytes(a)
        self.assertEqual(self.cli("--runs", str(self.runs))[0], 2)
        self.assertIn("slot", self.result()["projects"]["revenue"]["findings"][0])

    def test_does_not_overwrite_prior_output(self):
        self.assertEqual(self.cli("--demo")[0], 0)
        previous = (self.out / "pilot.json").read_bytes()
        self.assertEqual(self.cli("--demo", "--max-fuel-growth", "0")[0], 2)
        self.assertEqual((self.out / "pilot.json").read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
