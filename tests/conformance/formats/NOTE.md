# Vendored format conformance corpus

This directory is a pinned copy of the mavai family's declarative format
conformance corpus, published by the `mavai-R` repository as the
`formats-vX.Y.Z.zip` release asset (upstream: `mavai-R/inst/formats/`,
`manifest.yaml` plus `corpus/`). `tests/conformance/test_format_conformance.py`
drives this package's contract-file and services-file loaders over every
corpus case and asserts the manifest's binding obligations: the outcome
(loads / refused) and, for refusals, the category. Refusal message wording is
informational — the mapping from each category to this package's own message
is maintained in the test.

The judge integration suite also uses the same release’s `mock/judged.yaml`, vendored here unchanged.

Pinned at mavai-R commit `e9b490e7fc04938cd4ab86fcbe0b8558f932ef4e` for input-bound criterion operands. The museum mock, execution labels and corpus are copied from that revision.

Previous pin: **v0.17.1** — the judged cases stand without run
controls: `services-judges.yaml`, which the judged contract cases are
loaded with, no longer declares `pacing:` or `budget:`, and a judge's run
controls are the case `services-judges-run-controls.yaml`. Every judged
case is asserted with its message mapping except two **declared
exemptions**, which wait on run controls: that new case and
`judge-on-exhausted-fail`. Earlier pin: v0.17.0 — judged criteria: judged
checks (`judge:`, `rubric:`), the `language-model-judge` type with its
stock instructions and its `request-template:`, the judged exchange (the
input of a judge under test) and declared `retry:`; a contract case that
names a services file (the manifest's `services:`) is loaded with it.
Earlier pin: v0.16.1 — zero-failures criteria: `zero-failures: true`
on a contract criterion, its four valid cases and its four structural
refusal categories (`zero-failures-with-threshold`/`-with-tolerate`/
`-with-confidence`, `zero-failures-not-boolean`), all asserted. The pin also
brings the built-in stepper cases and `lm-deadline-range`, asserted with
their message mappings, and the run-controls cases (`pacing:`, `budget:`),
which this package has not implemented yet: they are **declared exemptions**
in `test_format_conformance.py`, each naming its category, the amendment,
the open bundle that owes it and the date declared — reported as expected
failures, counted, never silent. With exemptions declared, this package does
not claim full conformance at this pin. Earlier pin: v0.10.5 — named path anchors: the `roots:`
block and `@<name>/` references in both formats, the services format's
first file-referencing position (`system-prompt: {file: <path>}`), and
their eight refusal categories (structural `roots-block-malformed`/
`roots-name-shape`/`roots-value-malformed`/
`lm-system-prompt-file-malformed`, semantic `roots-reference-undeclared`/
`roots-dead-declaration`/`roots-directory-missing`/
`services-roots-reference-undeclared`), plus the corpus `assets/`
directory the valid cases anchor to. Earlier pin: v0.10.4 — the graded
set claim: the composite
`set-of:` form (required/optional member lists, `min-present:` floor,
`refuse-extras:` allowance) with membership semantics — a set is a set,
duplicates collapse with a loader warning, pinned by the
`contract-set-of-duplicate-member.yaml` valid case — and its categories
(structural `set-of-without-optional`/`set-of-min-present-malformed`,
semantic `set-of-lists-overlap`/`set-of-min-present-bounds`). Earlier
pin: v0.10.0 — the partial-credit and default-view
amendments: `optional:`/`optional-slack:` with the structural categories
`optional-slack-malformed`/`optional-operand`/`optional-on-parses`, and the
path-conditional default subject view, which retires the structural
`path-without-in` category in favour of the semantic
`default-view-unresolvable` (its old case reworked as
`default-view-no-views.yaml`). Earlier pins: v0.9.5 (the boolean form `is:`
and its refusal category `is-operand-not-boolean`); v0.9.4 (the
value-comparison forms — the numeric sextet `eq`/`ne`/`lt`/`le`/`gt`/`ge`,
`not-equals`, `equals-ci`, `is-null`, and the collective
`equals-set`/`contains-set`/`count-equals`; v0.9.4 isolates v0.9.3's
scalar case to a single criterion after this adoption surfaced its
two-criteria-plus-per-input-`expected:` contradiction — a corpus defect,
the triage discipline's second live exercise); v0.9.2 (the max-iterations
cases isolated to their category after this adoption surfaced that
v0.9.1's two `optimization-max-iterations-*` cases refused before
reaching their category — a corpus defect).
The copy is vendored, not fetched, so the build passes offline; bump it by
replacing `manifest.yaml` and `corpus/` with the contents of the new
release's `formats-vX.Y.Z.zip` and updating this pin note.

The published JSON Schemas are deliberately not vendored: they are the
structural projection consumed by the oracle's own build; this package's
obligation is loader conformance against the corpus and manifest.
