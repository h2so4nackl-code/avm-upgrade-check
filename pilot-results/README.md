# Local pilot evidence

- Baseline: official AVM SDK 0.6.7 Linux x86_64 bundle.
- Candidate: official AVM SDK 0.6.8 Linux x86_64 bundle.
- In each project, both runs use the same pinned standalone commit and the
  same Rust 1.99.1 and Binaryen 133 settings.
- Both runtimes ran 109 native Revenue Hub tests and 77 native Vesting Streams
  tests. These totals count successful test cases in the workspace native tests,
  not local-stand invocations, fixture oracles or lints.
- The normalized per-run JSON files feed the CLI comparator. Each project
  comparison folder has JSON and Markdown. These are local results; the
  included GitHub workflow was checked with actionlint, not run as a hosted job.
- The scenarios use only synthetic asset state on a disposable local stand.
  No wallet funding, approvals, network deploy or GitHub write occurred.

## Revenue Hub FUEL control

One paired Audit invocation (also captured in replay) used different FUEL in
the two end-to-end runs despite the same WASM and the same input length. The
synthetic calls use runtime-generated identities and therefore do not pass
byte-identical inputs. As a control, I replayed **each captured input** on
**both** AVM bundles, using the same optimized Audit WASM and expected output.
The first vector consumed 1,472,895 FUEL on both, the second 1,513,890 on both.
Thus the observed delta for this case follows the input, not the SDK version.
See `revenue-fixed-input-control.json` for hashes and measured counters.
