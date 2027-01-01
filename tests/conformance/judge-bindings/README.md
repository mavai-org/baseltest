# Baseline assignment conformance

The schema packaged in `src/baseltest/baseline/mavai-baseline-2.schema.json`, the v1 museum control and the selection and declaration cases come from mavai-R v0.17.7. Its published interchange archive has SHA-256 `52a2834c3a47114f5237e8241582527403903ecedff502ed43809fa8f02681c3`.

The `records` directory contains the byte strings from the release's `scripts/judge_bindings/replay.py` records dictionary, each named by its case key. This includes deliberately broken YAML and invalid fingerprints. The `exports` directory contains ten original family measurements. Check the latter with `shasum -a 256 -c SHA256SUMS` from this directory. Reformatting any record will invalidate its integrity check.

Run the offline reader and public sizing tests from the repository root with

```sh
python -m pytest --no-cov tests/conformance/test_judge_bindings.py tests/declarative/judging/test_assignment_sizing.py
```

The public TEST replay supplies the foreign input and judge fingerprints where the Python runtime normally computes its own. The contract independently declares the slot order. The test exercises discovery, sizing, feasibility and power with the actual exported bytes and a scripted endpoint. A separate native MEASURE round trip uses the Python fingerprints without substitutions.

For contract-aware use, pass the active contract's `judge_bindings` to `resolve_baseline`, including an explicit empty site list for an unjudged declaration. Use a file path for explicit selection and a directory for discovery. A failed selection carries its reason and an ordered list of diagnostics. Historical v1 records remain readable with `read_baseline`. Run `basel measure` again before using them for declarative empirical tests.
