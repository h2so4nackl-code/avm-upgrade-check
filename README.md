# AVM Upgrade Check v5.0.0

Before deploying an AVM update, run the **same project source and synthetic local
stand journey** against two pinned AVM runtime bundles and compare the results.
The pilot covers Revenue Hub and Vesting Streams, with SDK 0.6.7 as the baseline
and 0.6.8 as the candidate. It does not publish to a network, sign external
transactions, connect a real wallet, or require tokens or credentials.

## Use it

Copy this directory into its own GitHub repository, including the hidden
`.github/workflows/avm-upgrade-check.yml`. Run **Actions → AVM Upgrade Check →
Run workflow**. The workflow adds one Markdown summary per project and archives
the normalized inputs, machine-readable comparison and raw logs. It uses
read-only repository permissions and verifies the SDK and optimizer archives by
SHA-256 before extraction.

To run the same pipeline locally on Linux x86_64 (or WSL2), install Git,
curl, Python 3.11+, Rustup and the pinned tools:

```sh
rustup toolchain install 1.99.1 --profile minimal --component rustfmt --component clippy --target wasm32-unknown-unknown
python3 -m venv .venv
. .venv/bin/activate
pip install --only-binary=:all: blake3==1.0.11
python -m unittest discover -s tests -v
for project in revenue vesting; do
  for sdk in 0.6.7 0.6.8; do
    python upgrade_check.py run --project "$project" --sdk "$sdk" --out "runs/$project-$sdk"
  done
  python upgrade_check.py compare "runs/$project-0.6.7/run.json" \
    "runs/$project-0.6.8/run.json" --out "runs/$project-compare"
done
```

A run directory must not already exist. Preserve its `run.json` even if its
suite failed; the comparison is what distinguishes baseline failure from a
candidate failure. Optional `--max-wasm-growth N` makes growth of a single
optimized artifact by more than N bytes a failure. Without it, size and hash
changes are informational.

## Optional strict budgets

Add these options to an offline `compare` command when you want missing
measurement coverage to block a pass:

- `--max-fuel-growth N` permits at most N **FUEL** more per invocation. It
  requires every captured position to match the code, execution shape and
  recorded SHA-256 of the input bytes. A partial overlap or missing input
  hash is **INCONCLUSIVE**, not a pass and not a regression. The baseline
  and candidate must still have equivalent ordered fixture call outcomes.
- `--max-charge-growth N` permits at most N **raw charged_shells** more per
  call. It requires a receipt charge for every compared call on both
  sides. This is a separate metric, not FUEL or a mainnet fee estimate.

Thresholds are exact nonnegative integers. Improvements at other
positions do not offset a breach. A behavioral failure is not masked by
an inconclusive budget. These gates compare recorded local fixture data,
not production admission or the provenance of a saved report. The bundled
pilot runs use different synthetic input bytes at some positions, so they
are useful behavioral comparisons but do not pass the strict FUEL gate.

## What the report means

- **PASS (0):** both local suites passed; compared accounting and call
  outcomes agree; configured size limits are satisfied.
- **FAIL (1):** a passing baseline and failing candidate suite, a difference in
  accounting or local call outcomes, or a size-budget violation. The raw logs
  are needed to distinguish a product regression from an environmental failure
  within the suite.
- **INCONCLUSIVE (2):** no reliable passing baseline, or missing/invalid input
  or a setup/collection failure. It is not a pass and is not proof of a
  regression.

The comparison pins each standalone repository commit across both runs, uses
the same Rust and optimizer versions, and says which SDK bundle was used. It
measures the **optimized application WASM** and compares the existing native,
build and local-stand checks; it does not claim to isolate changes in the guest
library or compare the separately evolved example source shipped inside each
SDK. Project source is not changed to fit the older runtime.

Where the stand supplies a receipt, the report includes its exact raw
`charged_shells` for the same ordered calls. This can include non-compute
charges and **is not execution FUEL**. See the [AVM fee model](https://github.com/gosh-sh/avm-sdk/blob/072352bac1c682505625d60ed6b92ce6618db63c/docs/fuel-and-fees.md).

For FUEL, the tool reruns the successful synthetic journey with the bundled
stand's `AVM_COMBINED_EXECUTION_PATH`, the same mechanism the SDK
[uses for its own FUEL probes](https://github.com/gosh-sh/avm-sdk/blob/072352bac1c682505625d60ed6b92ce6618db63c/scripts/tests/input_fuel.py).
The instrumented rerun must preserve accounting totals and the original ordered
call outcomes before its trace is accepted. The comparator uses exact stand
counters only at positions where the code hash, entrypoint, input size, status,
budget and output cap match. The report shows how many observations were paired. This pairs structurally
matching fixture invocations, not byte-identical input: synthetic identities,
addresses and state can differ. The counter covers captured guest executions,
including those during replay if present, not a transaction fee or a
mainnet estimate. If the trace shape changed or is absent, exact FUEL is
marked unavailable and no estimate is substituted. To recapture after a
completed pass, run `python upgrade_check.py measure-fuel RUN_DIR`.
Raw traces are temporary because they include full test inputs and outputs;
published artifacts contain only normalized values and hashes.
The tool does not qualify network deployment, on-chain fees, or migration of
funded contracts.

Source and version pins are in `upgrade_check.py`. The two-project fixture is
intentionally fixed, so that comparison behavior stays reproducible.
To adopt it for a new project, define that project's immutable source, an
adapter for its existing checks, and its accounting/call fixtures before adding
it to the matrix.

## Gate both pinned projects together offline

For an offline demonstration with the included historical runs, use
`python3 upgrade_check.py compare-pilot --demo --out pilot-demo`.
For fresh saved evidence, use
`python3 upgrade_check.py compare-pilot --runs runs --out pilot-review`.
The latter expects all four `<project>-<sdk>/run.json` files from the
commands above; each input must match its project and SDK slot.
Use a new output directory. Review `pilot.md` and `pilot.json`, which
preserve both project results and any optional strict budgets.

Exit 0 requires both projects to pass. Exit 1 indicates at least one
failing comparison even if the other project has incomplete evidence.
Exit 2 indicates no measured failure but at least one inconclusive project
(or invalid invocation). The reports are local, unauthenticated evidence.

### Offline review safeguards

The pilot JSON includes run_input_sha256 for each parsed, slot-matching run. These hashes cover the exact input bytes, including whitespace, and do not authenticate the evidence.
