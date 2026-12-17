#!/usr/bin/env python3
"""Compare pinned AVM runtime bundles using fresh, identical project snapshots."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

VERSION = "5.0.0"
MAX_JSON = 16 * 1024 * 1024
SDK = {
    "0.6.7": ("avm-dev-9771f1638e96-sdk-6adc85f1ff37",
              "3b48dba2e9be22ec2072dc75a26b289724e6facf2f11ea7513e9e89ec23372eb"),
    "0.6.8": ("avm-dev-11451d4a83c8-sdk-072352bac1c6",
              "64075ed80d74058a663defe008e5786c05bca86a2d32b19f18cb6a29c0ae8efa"),
}
PROJECTS = {
    "revenue": ("avm-revenue-hub", "381307d73cb83d7586c11563199ba57f2cbbd573",
                ("vault", "receiver", "audit")),
    "vesting": ("avm-vesting-streams", "b6b9c506bfde174ddd7ad32c5905bd143e0b4c06",
                ("vesting", "receiver")),
}
BINARYEN = "2dc9c7813f5375db93d96ead4b78222fcc3e2677bbb832297af4797782a37489"
SDK_ARCHIVE = "avm-sdk-linux-x86_64.tar.gz"
SCHEMA = 1


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def read_json(path, *, include_digest=False):
    if not path.is_file():
        raise ValueError("JSON input must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    if len(raw) > MAX_JSON:
        raise ValueError("JSON input exceeds 16 MiB")
    def unique(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("duplicate JSON field")
            obj[key] = value
        return obj
    def reject_constant(_):
        raise ValueError("nonfinite JSON value")
    document = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)
    return (document, hashlib.sha256(raw).hexdigest()) if include_digest else document


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def command(argv, cwd, log, extra_env=None):
    log.parent.mkdir(exist_ok=True, parents=True)
    env = dict(os.environ)
    env.update(GIT_TERMINAL_PROMPT="0", PYTHONOPTIMIZE="", PYTHONUNBUFFERED="1")
    for key in ("AVM_LOCAL_STAND", "AVM_CONTRACT_BUILD", "AVM_WASMTIME_PROFILE",
                "CARGO_TARGET_DIR", "AVM_GUEST_CHECKER_TARGET_DIR",
                "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(key, None)
    if (cwd.parent / "tmp").is_dir():
        env.update(TMPDIR=str(cwd.parent / "tmp"), AVM_EVIDENCE_DIR=str(cwd.parent / "evidence"))
    env.pop("AVM_COMBINED_EXECUTION_PATH", None)
    if extra_env:
        env.update(extra_env)
    with log.open("ab") as f:
        return subprocess.run(argv, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT,
                              timeout=1500, check=False).returncode


def checked(argv, cwd, log):
    if (rc := command(argv, cwd, log)) != 0:
        raise RuntimeError(f"{argv[0]} exited {rc}; see {log.name}")


def download(url, archive, expected, log):
    checked(["curl", "-fLsS", "--retry", "2", "--max-time", "180", url, "-o", str(archive)],
            archive.parent, log)
    if sha(archive) != expected:
        raise ValueError(f"{archive.name} SHA-256 mismatch")


def uint(v):
    if isinstance(v, str) and re.fullmatch(r"[0-9]{1,39}", v):
        v = int(v)
    if type(v) is int and 0 <= v < 2**128:
        return v
    raise ValueError("invalid u128 metric")


def evidence(project, src, dest, journey_path=None):
    optimization = read_json(dest / "optimization.json")["contracts"]
    journey = read_json(journey_path or dest / ("journey.json" if project == "revenue" else "avm-e2e.json"))
    if journey["status"] != "PASS":
        raise ValueError("missing successful local journey")
    artifacts = {}
    for name in PROJECTS[project][2]:
        params = optimization[name]
        contract = src / "contracts" / name
        wasm = contract / "target/avm/contract.wasm"
        data = {"bytes": wasm.stat().st_size, "sha256": sha(wasm)}
        if data != dict(bytes=params["optimized_bytes"], sha256=params["optimized_sha256"]):
            raise ValueError(f"{name}: optimized WASM differs from build report")
        artifacts[name] = data
    return {"wasm": artifacts, **journey_evidence(project, journey)}


def journey_evidence(project, journey):
    # Match the entire call schedule before comparing individual receipt charges.
    # Wallet calls can trigger internal messages; a receipt is not a FUEL counter.
    calls = []
    for entry in journey["journal"]:
        if entry["operation"] != "call":
            continue
        result = entry["result"]
        receipt = result.get("receipt") or {}
        charge = receipt.get("charged_shells")
        calls.append({
            "method": entry["options"]["method"],
            "exit_code": entry["exit_code"],
            "status": result.get("status"),
            "status_code": result.get("status_code"),
            "charged_shells": None if charge is None else uint(charge),
        })
    accounting = journey["accounting"]
    keys = ("received", "paid", "pending") if project == "revenue" else ("claimed", "refunded", "pending")
    totals = {k: uint(accounting[k]) for k in keys}
    if not calls:
        raise ValueError("empty call journal")
    return {"accounting": totals, "calls": calls}


def fuel_rows(trace):
    observed = []
    for line in trace.read_text().splitlines():
        row = dict(cell.split("=", 1) for cell in line.split("\t"))
        if row["entrypoint"] not in ("init", "process_message", "process_batch"):
            raise ValueError("unrecognized FUEL trace entrypoint")
        if not re.fullmatch(r"[a-f0-9]{64}", row["code_hash"]):
            raise ValueError("unrecognized FUEL trace code hash")
        if not re.fullmatch(r"(?:[a-f0-9]{2})*", row["input"]):
            raise ValueError("invalid FUEL trace input encoding")
        observed.append({"code_hash": row["code_hash"], "entrypoint": row["entrypoint"],
                         "input_bytes": len(row["input"]) // 2,
                         "input_sha256": hashlib.sha256(bytes.fromhex(row["input"])).hexdigest(),
                         "result": row["result"],
                         "vm_status": uint(row["vm_status"]), "fuel_budget": uint(row["fuel_budget"]),
                         "output_cap": uint(row["output_cap"]), "fuel_used": uint(row["fuel_used"])})
    if not observed:
        raise ValueError("empty FUEL capture")
    return observed


def collect_fuel(src, sdk, out, baseline):
    with tempfile.TemporaryDirectory(prefix="fuel-", dir=out) as name:
        work = Path(name)
        trace = work / "stand.tsv"
        journey = work / "journey.json"
        rc = command(["python3", "scripts/e2e.py", "--sdk", str(sdk), "--output", str(journey)],
                     src, out / "fuel.log",
                     {"AVM_COMBINED_EXECUTION_PATH": str(trace), "TMPDIR": name})
        if rc:
            raise ValueError("instrumented local journey did not pass; see fuel.log")
        instrumented = read_json(journey)
        if instrumented["status"] != "PASS":
            raise ValueError("instrumented local journey did not pass; see fuel.log")
        measured = journey_evidence(baseline["project"], instrumented)
        if measured["accounting"] != baseline["accounting"] or schedule(measured) != schedule(baseline):
            raise ValueError("instrumented journey changed accounting or ordered call outcomes")
        return fuel_rows(trace)


def run(project, version, out):
    out.mkdir(parents=True, exist_ok=False)
    dest = out / "evidence"
    dest.mkdir()
    (out / "tmp").mkdir()
    src = out / "src"
    repo, rev, _ = PROJECTS[project]
    tag, digest = SDK[version]
    report = {"schema": SCHEMA, "project": project, "source": rev,
              "sdk_version": version, "sdk_tag": tag, "sdk_archive_sha256": digest,
              "optimizer_sha256": BINARYEN, "status": "inconclusive"}
    try:
        log = out / "setup.log"
        src.mkdir()
        checked(["git", "init", "-q"], src, log)
        checked(["git", "fetch", "-q", "--depth=1", "--no-tags",
                 f"https://github.com/h2so4nackl-code/{repo}.git", rev], src, log)
        checked(["git", "checkout", "-q", "--detach", rev], src, log)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
        if head != rev:
            raise ValueError("checked out an unexpected source commit")
        archive = out / SDK_ARCHIVE
        download(f"https://github.com/gosh-sh/avm-sdk/releases/download/{tag}/{SDK_ARCHIVE}",
                 archive, digest, log)
        checked(["tar", "--no-same-owner", "-xf", str(archive)], out, log)
        sdk = out / "avm-sdk-linux-x86_64"
        binaryen = out / "binaryen.tar.gz"
        download("https://github.com/WebAssembly/binaryen/releases/download/version_133/"
                 "binaryen-version_133-x86_64-linux.tar.gz", binaryen, BINARYEN, log)
        opt = out / "binaryen-version_133/bin/wasm-opt"
        checked(["tar", "--no-same-owner", "-xf", str(binaryen), str(opt.relative_to(out))], out, log)
        checked(["cargo", "+1.99.1", "fetch", "--locked"], src, log)
        if project == "revenue":
            checked(["cargo", "+1.99.1", "fetch", "--locked", "--manifest-path",
                     "tests/fixtures/state-boundary/Cargo.toml"], src, log)
            args = ["--sdk", str(sdk), "--optimizer", str(opt), "--out", str(dest)]
        else:
            args = [str(sdk), str(opt)]
        rc = command(["bash", "scripts/check.sh", *args], src, out / "suite.log")
        if rc:
            report.update(status="failed", detail=f"Local project suite exit {rc}; see suite.log.")
            if (dest / "commands.json").is_file():
                report["failed_step"] = read_json(dest / "commands.json")[-1]["label"]
        else:
            report.update(evidence(project, src, dest), status="passed")
            try:
                report["fuel"] = collect_fuel(src, sdk, out, report)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
                report.update(fuel=None, fuel_reason=str(err))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError) as err:
        report.update(status="inconclusive", detail=str(err))
    write_json(out / "run.json", report)
    print(f"{project} SDK {version}: {report['status']}")
    return {"passed": 0, "failed": 1, "inconclusive": 2}[report["status"]]


def schedule(run):
    return [{key: call[key] for key in ("method", "exit_code", "status", "status_code")}
            for call in run["calls"]]


def compare(base, candidate, max_wasm_growth):
    metadata = ("schema", "project", "source", "optimizer_sha256")
    project = base["project"]
    if (
        any(base[k] != candidate[k] for k in metadata)
        or base["schema"] != SCHEMA or project not in PROJECTS
        or base["source"] != PROJECTS[project][1] or base["optimizer_sha256"] != BINARYEN
        or base["sdk_version"] == candidate["sdk_version"]
        or any((r["sdk_tag"], r["sdk_archive_sha256"]) != SDK.get(r["sdk_version"])
               for r in (base, candidate))
    ):
        raise ValueError("inputs must match pinned project/source and optimizer; SDKs must differ")
    report = {"schema": SCHEMA, "project": project, "source": base["source"],
              "baseline_sdk": base["sdk_version"], "candidate_sdk": candidate["sdk_version"],
              "baseline_status": base["status"], "candidate_status": candidate["status"],
              "verdict": "INCONCLUSIVE", "findings": [], "wasm": {}, "charges": None,
              "fuel": None, "fuel_reason": "No comparable stand execution trace."}
    for label, r in (("baseline", base), ("candidate", candidate)):
        if r["status"] not in {"passed", "failed", "inconclusive"}:
            raise ValueError("invalid run status")
        if r["status"] != "passed":
            report["findings"].append(f"{label} {r['status']}: {r.get('failed_step') or r.get('detail', 'no details')}")
    if base["status"] != "passed" or candidate["status"] != "passed":
        if base["status"] == "passed" and candidate["status"] == "failed":
            report["verdict"] = "FAIL"
        return report
    report["verdict"] = "PASS"
    def fail(msg):
        report["findings"].append(msg)
        report["verdict"] = "FAIL"
    expected = set(PROJECTS[project][2])
    if set(base["wasm"]) != expected or set(candidate["wasm"]) != expected:
        raise ValueError("incomplete artifact set")
    for contract in sorted(expected):
        before, after = base["wasm"][contract], candidate["wasm"][contract]
        delta = uint(after["bytes"]) - uint(before["bytes"])
        for item in (before, after):
            if not re.fullmatch("[0-9a-f]{64}", item["sha256"]):
                raise ValueError("bad WASM hash")
        report["wasm"][contract] = dict(baseline=before["bytes"], candidate=after["bytes"],
                                        delta=delta, hash_changed=before["sha256"] != after["sha256"])
        if max_wasm_growth is not None and delta > max_wasm_growth:
            fail(f"{contract} grew {delta} B (maximum allowed: {max_wasm_growth} B)")
    report["accounting"] = {"baseline": base["accounting"], "candidate": candidate["accounting"]}
    if base["accounting"] != candidate["accounting"]:
        fail("Scenario accounting totals changed.")
    if not base["calls"] or schedule(base) != schedule(candidate):
        fail("Local call schedule or outcome changed; charges are not comparable.")
        return report
    samples = []
    for index, (old, new) in enumerate(zip(base["calls"], candidate["calls"]), 1):
        a, b = old["charged_shells"], new["charged_shells"]
        if a is not None and b is not None:
            samples.append({"call": index, "method": old["method"], "baseline": uint(a),
                            "candidate": uint(b), "delta": uint(b) - uint(a)})
    report["charges"] = {"unit": "receipt charged_shells (raw; not FUEL)",
                         "matched": len(samples), "calls": len(base["calls"]),
                         "baseline": sum(x["baseline"] for x in samples) if samples else None,
                         "candidate": sum(x["candidate"] for x in samples) if samples else None,
                         "samples": samples}
    old_fuel = base.get("fuel")
    new_fuel = candidate.get("fuel")
    if old_fuel and new_fuel:
        def identity(x):
            return tuple(x[k] for k in ("code_hash", "entrypoint", "input_bytes", "result",
                                         "vm_status", "fuel_budget", "output_cap"))

        def shape(rows):
            return [(x["entrypoint"], x["result"], x["vm_status"]) for x in rows]

        if shape(old_fuel) == shape(new_fuel):
            invocations = []
            for index, (old, new) in enumerate(zip(old_fuel, new_fuel), 1):
                if identity(old) != identity(new):
                    continue
                a, b = uint(old["fuel_used"]), uint(new["fuel_used"])
                identical = None
                hashes = (old.get("input_sha256"), new.get("input_sha256"))
                if all(isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h) for h in hashes):
                    identical = hashes[0] == hashes[1]
                invocations.append({"invocation": index, "code_hash": old["code_hash"],
                                    "entrypoint": old["entrypoint"], "input_bytes_equal": identical,
                                    "baseline": a, "candidate": b, "delta": b - a})
            if invocations:
                report["fuel"] = {"unit": "stand execution FUEL, including replay when captured",
                                  "baseline": sum(x["baseline"] for x in invocations),
                                  "candidate": sum(x["candidate"] for x in invocations),
                                  "observed_per_run": len(old_fuel), "invocations": invocations}
                report["fuel_reason"] = None
            else:
                report["fuel_reason"] = "The trace shape changed in every invocation; FUEL was not paired."
        else:
            report["fuel_reason"] = "The ordered execution outcomes differ; FUEL was not paired."
    else:
        report["fuel_reason"] = base.get("fuel_reason") or candidate.get("fuel_reason") or report["fuel_reason"]

    return report


def apply_metric_budgets(result, max_fuel_growth=None, max_charge_growth=None):
    """Apply strict, optional gates to a comparison without hiding behavioral failures."""
    if max_fuel_growth is None and max_charge_growth is None:
        return result
    limits = {}
    if max_fuel_growth is not None:
        fuel = result.get("fuel")
        rows = fuel["invocations"] if fuel else []
        eligible = [row for row in rows if row["input_bytes_equal"] is True]
        limits["fuel"] = (max_fuel_growth, eligible, fuel["observed_per_run"] if fuel else None,
                          "invocation", "paired byte-identical executions")
    if max_charge_growth is not None:
        charges = result.get("charges")
        limits["charged_shells"] = (max_charge_growth, charges["samples"] if charges else [],
                                    charges["calls"] if charges else None, "call", "receipts for all ordered calls")
    checks = {}
    for kind, (limit, rows, expected, index, coverage) in limits.items():
        check = {"maximum_growth": uint(limit), "eligible": len(rows), "observed_per_run": expected,
                 "coverage_rule": coverage}
        if not rows or len(rows) != expected:
            check.update(verdict="INCONCLUSIVE", violations=[])
            result["findings"].append(f"{kind} budget inconclusive: need {coverage}.")
        else:
            failures = [{index: row[index], "delta": row["delta"]} for row in rows if row["delta"] > limit]
            check.update(verdict="FAIL" if failures else "PASS", violations=failures)
            if failures:
                result["findings"].append(f"{kind} budget exceeded at {len(failures)} positions.")
        checks[kind] = check
    result["metric_budgets"] = checks
    statuses = {check["verdict"] for check in checks.values()}
    if result["verdict"] == "FAIL" or "FAIL" in statuses:
        result["verdict"] = "FAIL"
    elif "INCONCLUSIVE" in statuses:
        result["verdict"] = "INCONCLUSIVE"
    return result


def markdown(r):
    def safe(s):
        return re.sub(r"[^a-zA-Z0-9 ._:,()/+\-]", "?", str(s))[:300]
    s = [f"### {safe(r['project'])}: {r['verdict']}",
         f"SDK {r['baseline_sdk']} to {r['candidate_sdk']} | same source `{r['source'][:12]}`",
         f"Suites: {r['baseline_status']} / {r['candidate_status']}", ""]
    if r["wasm"]:
        s += ["| Optimized WASM | Before (B) | After (B) | Delta (B) | Hash changed |",
              "|---|---:|---:|---:|---|"]
        for k, v in r["wasm"].items():
            s.append(f"| {k} | {v['baseline']} | {v['candidate']} | {v['delta']:+d} | {v['hash_changed']} |")
        s.append("")
    if r["charges"] is not None:
        c = r["charges"]
        if c["matched"]:
            s.append(f"Local receipt charges (raw, not FUEL): {c['baseline']} → {c['candidate']} "
                     f"over {c['matched']} of {c['calls']} matched calls.")
            largest = sorted((x for x in c["samples"] if x["delta"]),
                             key=lambda x: (-abs(x["delta"]), x["call"]))[:3]
            for x in largest:
                s.append(f"- Call {x['call']} ({safe(x['method'])}): {x['delta']:+d} raw SHELL.")
        else:
            s.append("Local receipt charges: unavailable for all matched calls.")
    if r["fuel"] is not None:
        f = r["fuel"]
        delta = f["candidate"] - f["baseline"]
        changes = sorted((x for x in f["invocations"] if x["delta"]),
                         key=lambda x: (-abs(x["delta"]), x["invocation"]))
        s.append(f"Stand execution FUEL: {f['baseline']} → {f['candidate']} ({delta:+d}) "
                 f"over {len(f['invocations'])} of {f['observed_per_run']} paired invocations; "
                 f"{len(changes)} changed.")
        for x in changes[:3]:
            match x["input_bytes_equal"]:
                case True: note = "byte-identical input"
                case False: note = "same input length, different input bytes"
                case _: note = "input equality not recorded"
            s.append(f"- Invocation {x['invocation']} ({safe(x['entrypoint'])}): "
                     f"{x['delta']:+d} FUEL ({note}).")
    else:
        s.append(f"FUEL: unavailable. {safe(r['fuel_reason'])}")
    for metric, budget in r.get("metric_budgets", {}).items():
        s.append(f"Budget ({metric}): {budget['verdict']}; maximum increase "
                 f"{budget['maximum_growth']} per position, {budget['eligible']} eligible positions.")
    s.append("")
    s.extend(f"- {safe(finding)}" for finding in r["findings"])
    return "\n".join(s) + "\n"


def compare_pilot(root, output, demo, wasm, fuel, charges):
    """Gate the entire pinned two-project pilot, even when some evidence is missing."""
    # Guard the complete input/output layout before writing; never overwrite evidence.
    root, output = root.resolve(strict=True), output.resolve()
    if not root.is_dir():
        raise ValueError("pilot input must be a directory")
    results, input_hashes = {}, {}
    for project in sorted(PROJECTS):
        try:
            runs = []
            for sdk in SDK:
                stem = f"{project}-{sdk}"
                path = (root / (f"{stem}.json" if demo else f"{stem}/run.json")).resolve(strict=True)
                if not path.is_relative_to(root):
                    raise ValueError("run input must stay within the pilot directory")
                run_data, digest = read_json(path, include_digest=True)
                if run_data["project"] != project or run_data["sdk_version"] != sdk:
                    raise ValueError("run does not match the pinned project and SDK slot")
                runs.append(run_data)
                input_hashes[stem] = digest
            result = compare(*runs, wasm)
            apply_metric_budgets(result, fuel, charges)
        except (ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
            detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            result = {"project": project, "verdict": "INCONCLUSIVE", "findings": [detail[:500]]}
        results[project] = result
    verdicts = {r["verdict"] for r in results.values()}
    verdict = "FAIL" if "FAIL" in verdicts else "INCONCLUSIVE" if "INCONCLUSIVE" in verdicts else "PASS"
    summary = {"format": "avm-upgrade-check/pilot-comparison-v1", "verdict": verdict,
               "scope": "saved local stand evidence only; provenance and network readiness are not verified",
               "demo": demo, "baseline_sdk": "0.6.7", "candidate_sdk": "0.6.8",
               "budgets": {"max_wasm_growth": wasm, "max_fuel_growth": fuel, "max_charge_growth": charges},
               "run_input_sha256": input_hashes, "projects": results}
    output.mkdir()
    lines = [f"# AVM pinned pilot: {verdict}", "", summary["scope"], ""]
    for project, result in results.items():
        lines.append(markdown(result) if "wasm" in result else
                     f"### {project}: INCONCLUSIVE (run missing, invalid, or in the wrong slot)\n")
    (output / "pilot.md").write_text("\n".join(lines))
    write_json(output / "pilot.json", summary)
    print(f"AVM pinned pilot: {verdict}")
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[verdict]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    cmd = parser.add_subparsers(dest="command", required=True)
    runner = cmd.add_parser("run")
    runner.add_argument("--project", choices=PROJECTS, required=True)
    runner.add_argument("--sdk", choices=SDK, required=True)
    runner.add_argument("--out", type=Path, required=True)
    fuel = cmd.add_parser("measure-fuel", help="Collect supplemental exact FUEL on a completed local run.")
    fuel.add_argument("directory", type=Path)
    report = cmd.add_parser("compare")
    report.add_argument("baseline", type=Path)
    report.add_argument("candidate", type=Path)
    pilot = cmd.add_parser("compare-pilot", help="Compare both pinned projects offline with one verdict.")
    source = pilot.add_mutually_exclusive_group(required=True)
    source.add_argument("--runs", type=Path, help="directory with the four project-SDK/run.json inputs")
    source.add_argument("--demo", action="store_true", help="use bundled historical pilot evidence")
    for mode in (report, pilot):
        mode.add_argument("--out", type=Path, required=True)
        mode.add_argument("--max-wasm-growth", type=int)
        mode.add_argument("--max-fuel-growth", type=int, help="FUEL increase per byte-identical invocation")
        mode.add_argument("--max-charge-growth", type=int, help="raw charged_shells increase per call")
    args = parser.parse_args()
    if args.command == "run":
        return run(args.project, args.sdk, args.out.resolve())
    if args.command == "measure-fuel":
        out = args.directory.resolve()
        r = read_json(out / "run.json")
        if r["status"] != "passed":
            parser.error("FUEL measurement requires a passed run")
        if r["wasm"] != evidence(r["project"], out / "src", out / "evidence")["wasm"]:
            parser.error("WASM artifacts changed after the original run")
        try:
            r["fuel"] = collect_fuel(out / "src", out / "avm-sdk-linux-x86_64", out, r)
            r.pop("fuel_reason", None)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
            r.update(fuel=None, fuel_reason=str(err))
        write_json(out / "run.json", r)
        print(f"{r['project']} {r['sdk_version']} exact FUEL: "
              f"{len(r['fuel']) if r['fuel'] is not None else r['fuel_reason']}")
        return 0 if r["fuel"] else 2
    if args.max_wasm_growth is not None and args.max_wasm_growth < 0:
        parser.error("--max-wasm-growth must not be negative")
    try:
        for limit in (args.max_fuel_growth, args.max_charge_growth):
            if limit is not None:
                uint(limit)
        if args.command == "compare-pilot":
            root = Path(__file__).resolve().parent / "pilot-results" if args.demo else args.runs
            return compare_pilot(root, args.out, args.demo, args.max_wasm_growth,
                                 args.max_fuel_growth, args.max_charge_growth)
        result = compare(read_json(args.baseline), read_json(args.candidate), args.max_wasm_growth)
        apply_metric_budgets(result, args.max_fuel_growth, args.max_charge_growth)
        args.out.mkdir(exist_ok=True, parents=True)
        write_json(args.out / "comparison.json", result)
        (args.out / "comparison.md").write_text(markdown(result))
        print(markdown(result), end="")
        return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[result["verdict"]]
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        print(f"Cannot compare: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
