import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from upgrade_check import BINARYEN, PROJECTS, SDK, compare, fuel_rows, markdown, uint


def run(version, status="passed"):
    tag, digest = SDK[version]
    return {"schema": 1, "project": "revenue", "source": PROJECTS["revenue"][1],
            "sdk_version": version, "sdk_tag": tag, "sdk_archive_sha256": digest,
            "optimizer_sha256": BINARYEN, "status": status,
            "wasm": {name: {"bytes": 100, "sha256": "a" * 64}
                     for name in PROJECTS["revenue"][2]},
            "accounting": {"received": 2, "paid": 2, "pending": 0},
            "calls": [{"method": "wallet.send", "exit_code": 0, "status": "ok",
                       "status_code": None, "charged_shells": 2**65},
                      {"method": "wallet.send", "exit_code": 2, "status": "error",
                       "status_code": 103, "charged_shells": None}]}


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.base, self.candidate = run("0.6.7"), run("0.6.8")

    def test_equal_with_missing_charge_and_no_fuel_guess(self):
        result = compare(self.base, self.candidate, None)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["charges"]["matched"], 1)
        self.assertEqual(result["charges"]["candidate"], 2**65)
        self.assertIsNone(result["fuel"])
        self.assertIn("not FUEL", markdown(result))

    def test_no_receipts_does_not_report_zero(self):
        for r in (self.base, self.candidate):
            r["calls"][0]["charged_shells"] = None
        result = compare(self.base, self.candidate, None)
        self.assertIsNone(result["charges"]["baseline"])
        self.assertIn("unavailable for all matched calls", markdown(result))

    def test_charge_increase_is_reported_but_not_a_failure(self):
        self.candidate["calls"][0]["charged_shells"] += 12
        result = compare(self.base, self.candidate, None)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["charges"]["samples"][0]["delta"], 12)
        self.assertIn("+12 raw SHELL", markdown(result))

    def test_exact_fuel_capture_and_pairing(self):
        with TemporaryDirectory() as d:
            p = Path(d) / "trace.tsv"
            p.write_text("entrypoint=init\tcode_hash=" + "a" * 64 +
                         "\tinput=00ff\tresult=ok\tvm_status=0\tfuel_budget=99"
                         "\toutput_cap=32\tfuel_used=50\n")
            self.base["fuel"] = fuel_rows(p)
            self.candidate["fuel"] = copy.deepcopy(self.base["fuel"])
        self.candidate["fuel"][0]["fuel_used"] += 9
        result = compare(self.base, self.candidate, None)
        self.assertEqual(result["fuel"]["invocations"][0]["delta"], 9)
        self.assertIn("Stand execution FUEL: 50 → 59 (+9)", markdown(result))

    def test_fuel_not_paired_across_other_input_lengths(self):
        row = dict(code_hash="a"*64, entrypoint="init", input_bytes=2, result="ok",
                   vm_status=0, fuel_budget=25, output_cap=32, fuel_used=11)
        self.base["fuel"] = [row]
        self.candidate["fuel"] = [dict(row, input_bytes=3)]
        result = compare(self.base, self.candidate, None)
        self.assertIsNone(result["fuel"])
        self.assertIn("trace shape changed", result["fuel_reason"])

    def test_fuel_compares_only_eligible_positions(self):
        row = dict(code_hash="a"*64, entrypoint="init", input_bytes=2, result="ok",
                   vm_status=0, fuel_budget=25, output_cap=32, fuel_used=11)
        self.base["fuel"] = [row, row]
        self.candidate["fuel"] = [dict(row, fuel_used=14), dict(row, code_hash="b"*64)]
        result = compare(self.base, self.candidate, None)
        self.assertEqual(result["fuel"]["observed_per_run"], 2)
        self.assertEqual(len(result["fuel"]["invocations"]), 1)
        self.assertEqual(result["fuel"]["candidate"] - result["fuel"]["baseline"], 3)

    def test_base_failure_is_inconclusive(self):
        self.base["status"] = "failed"
        self.assertEqual(compare(self.base, self.candidate, None)["verdict"], "INCONCLUSIVE")

    def test_candidate_failure_is_fail(self):
        self.candidate["status"] = "failed"
        self.assertEqual(compare(self.base, self.candidate, None)["verdict"], "FAIL")

    def test_setup_failure_is_not_regression(self):
        self.candidate["status"] = "inconclusive"
        self.assertEqual(compare(self.base, self.candidate, None)["verdict"], "INCONCLUSIVE")

    def test_same_source_required(self):
        self.candidate["source"] = "a" * 40
        with self.assertRaises(ValueError):
            compare(self.base, self.candidate, None)

    def test_bundle_identity_checked(self):
        self.candidate["sdk_archive_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            compare(self.base, self.candidate, None)

    def test_changed_call_cannot_be_compared(self):
        self.candidate["calls"][1]["status_code"] += 1
        result = compare(self.base, self.candidate, None)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIsNone(result["charges"])

    def test_growth_gate_opt_in(self):
        self.candidate["wasm"]["vault"]["bytes"] += 1
        self.assertEqual(compare(self.base, self.candidate, None)["verdict"], "PASS")
        self.assertEqual(compare(self.base, self.candidate, 1)["verdict"], "PASS")
        self.assertEqual(compare(self.base, self.candidate, 0)["verdict"], "FAIL")

    def test_incomplete_artifact_set_rejected(self):
        del self.candidate["wasm"]["vault"]
        with self.assertRaises(ValueError):
            compare(self.base, self.candidate, None)

    def test_accounting_change_fails(self):
        self.candidate["accounting"]["pending"] = 1
        self.assertEqual(compare(self.base, self.candidate, None)["verdict"], "FAIL")

    def test_exact_integer_only(self):
        self.assertEqual(uint(str(2**128 - 1)), 2**128 - 1)
        for value in (True, 1.0, -1, "1e2", None, 2**128):
            with self.subTest(value=value), self.assertRaises(ValueError):
                uint(value)

    def test_no_modification_of_inputs(self):
        before = copy.deepcopy(self.base)
        compare(self.base, self.candidate, 0)
        self.assertEqual(before, self.base)


if __name__ == "__main__":
    unittest.main()
