"""Judges: a contract's ``judge:`` forms joined to the services file.

Every judge a contract names is resolved once, before any sample: the name
must be a language-model judge or a three-label decision model, and a judge that runs on
a stock instruction must be used as that instruction states — with a rubric
where it reads one, without where it takes none. The judged check itself is
built here too: it hands the judge the input, the subject and the rubric,
and reads the judgement back as held, failed or undecided.
"""

import sys
import time
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any

from baseltest.contract import (
    FileInput,
    JudgeReport,
    MessageParts,
    Postcondition,
    PostconditionResult,
    UndecidedCause,
)

from .._errors import ContractConfigurationError
from .._judging import Judge, JudgeDefectError, Judgement, JudgementVerdict, RubricUse
from .._judging._request import template_reads_rubric
from .._parser import ContractDeclaration, Form, FormDeclaration
from .._parser._model import JudgedExchange
from .._services import (
    JUDGE_TYPE_NAME,
    ServiceDefinition,
    _decision_judge,
    build_judge,
    judge_fingerprint,
    judge_provenance,
    stock_name_mismatch,
)
from .._services._decision_model import _compact
from .._structured import path_selection

NO_JUDGES: Mapping[str, Judge] = MappingProxyType({})

# A judge's place in a run's identity: one covariate per judge, keyed by its
# service name under this prefix, its value the judge's fingerprint.
JUDGE_COVARIATE_PREFIX = "judge:"


def judge_covariate(name: str) -> str:
    """The covariate key under which a named judge enters a run's identity."""
    return f"{JUDGE_COVARIATE_PREFIX}{name}"


def judge_covariates(
    declaration: ContractDeclaration, services: Mapping[str, ServiceDefinition] | None
) -> dict[str, str]:
    """One identity entry per judge the contract names: ``judge:<name>`` → fingerprint.

    Every judge a contract names is part of what was measured, so each is a
    covariate of the run, compared like any other when a baseline is
    matched: a changed judge is a different measurement. The fingerprint
    covers what determines a judgement's content and leaves out the judge's
    retry policy, which only decides whether a judgement arrives — so
    tuning that invalidates no baseline.

    A name that does not resolve to a judge contributes nothing here; the
    instantiation refuses it with its own message.
    """
    covariates: dict[str, str] = {}
    for name in _identity_names(declaration, services):
        definition = (services or {}).get(name)
        if definition is not None and definition.type.name == JUDGE_TYPE_NAME:
            covariates[judge_covariate(name)] = judge_fingerprint(definition.configuration)
        elif definition is not None and definition.type.name == "decision-model":
            covariates[judge_covariate(name)] = _decision_judge.fingerprint(
                definition.configuration
            )
    return covariates


def decision_bindings(
    declaration: ContractDeclaration, services: Mapping[str, ServiceDefinition] | None
) -> dict[str, dict[str, str]]:
    """Empirical comparisons require a verified deployment and revision on both sides."""
    bindings = {}
    for name in _identity_names(declaration, services):
        definition = (services or {}).get(name)
        if definition and definition.type.name == "decision-model":
            profile = _decision_judge.identity(definition.configuration)
            bindings[name] = (
                {
                    "state": "verified",
                    "deployment": profile["deployment"],
                    "revision": profile["revision"],
                }
                if profile["deployment"] and profile["revision"]
                else {"state": "unresolved"}
            )
    return bindings


def judge_disclosure(
    declaration: ContractDeclaration, services: Mapping[str, ServiceDefinition] | None
) -> dict[str, str]:
    """Each named judge's full resolved configuration, as provenance entries.

    Everything the judge ran under, its retry policy included, keyed
    ``judge:<name>:<entry>`` — recorded beside the fingerprint and never
    compared: what is compared is the fingerprint.
    """
    entries: dict[str, str] = {}
    for name in _identity_names(declaration, services):
        definition = (services or {}).get(name)
        if definition is not None and definition.type.name == "decision-model":
            for key, value in {
                **_decision_judge.identity(definition.configuration),
                **{k: v for k, v in definition.configuration.items() if k in ("retry", "pacing")},
            }.items():
                if value is not None:
                    entries[f"{judge_covariate(name)}:{key}"] = (
                        str(value) if not isinstance(value, dict) else _compact(value)
                    )
            continue
        if definition is None or definition.type.name != JUDGE_TYPE_NAME:
            continue
        for key, value in judge_provenance(definition.configuration).items():
            entries[f"{judge_covariate(name)}:{key}"] = value
    return entries


def changed_judges(mismatched_keys: tuple[str, ...]) -> tuple[str, ...]:
    """The judges among a baseline's differing identity keys, by name."""
    return tuple(
        key.removeprefix(JUDGE_COVARIATE_PREFIX)
        for key in mismatched_keys
        if key.startswith(JUDGE_COVARIATE_PREFIX)
    )


def _identity_names(
    declaration: ContractDeclaration, services: Mapping[str, ServiceDefinition] | None
) -> list[str]:
    names = _judge_names(declaration)
    subject = (services or {}).get(declaration.service)
    if (
        subject
        and subject.type.name == "decision-model"
        and isinstance(declaration.inputs[0], JudgedExchange)
        and declaration.service not in names
    ):
        names.append(declaration.service)
    return names


def _judge_names(declaration: ContractDeclaration) -> list[str]:
    """The distinct judges the contract names, in declared order."""
    names: list[str] = []
    for _where, form in _judged_forms(declaration):
        name = str(form.argument)
        if name not in names:
            names.append(name)
    return names


def _judged_forms(declaration: ContractDeclaration) -> list[tuple[str, FormDeclaration]]:
    """Every judged form of the contract with where it stands, in declared order."""
    found = [
        (f"criterion {criterion.name!r}", form)
        for criterion in declaration.criteria
        for form in criterion.forms
        if form.form is Form.JUDGE
    ]
    found.extend(
        (f"expected for input {input_index + 1}", form)
        for input_index, _value, forms in declaration.expected_pairs
        for form in forms
        if form.form is Form.JUDGE
    )
    return found


def _judge_definition(
    name: str, where: str, services: Mapping[str, ServiceDefinition]
) -> ServiceDefinition:
    definition = services.get(name)
    if definition is None:
        judges = sorted(
            service
            for service, entry in services.items()
            if entry.type.name in (JUDGE_TYPE_NAME, "decision-model")
        )
        declared = f"declared judges: {', '.join(judges)}" if judges else "none is declared"
        raise ContractConfigurationError(
            f"{where}: `judge: {name}` names no service in the services file — a judge "
            f"is a service of `type: {JUDGE_TYPE_NAME}` or a three-label decision-model "
            f"({declared})"
        )
    if definition.type.name not in (JUDGE_TYPE_NAME, "decision-model"):
        raise ContractConfigurationError(
            f"{where}: `judge: {name}` names a service of type "
            f"{definition.type.name!r} — a judge is a service of `type: {JUDGE_TYPE_NAME}` "
            "or a three-label decision-model"
        )
    return definition


def _refuse_stock_misuse(judge: Judge, form: FormDeclaration, where: str) -> None:
    """A stock instruction states whether it reads a rubric; hold the contract to it.

    A judge on the author's own instruction is not checked: the reader
    cannot know what that instruction means. A judge with its own request
    template is checked on one point: a template with no ``{{rubric}}``
    cannot be given a rubric, which would be dropped unsent.
    """
    template = judge.request_template
    if template is not None and form.rubric is not None and not template_reads_rubric(template):
        raise ContractConfigurationError(
            f"{where}: judge {judge.name!r} declares a `request-template:` with no "
            "`{{rubric}}` placeholder, so it takes no rubric — remove the `rubric:`, or "
            "add `{{rubric}}` to the judge's template"
        )
    stock = judge.stock
    if stock is None:
        return
    if stock.rubric is RubricUse.REQUIRED and form.rubric is None:
        raise ContractConfigurationError(
            f"{where}: judge {judge.name!r} runs on the stock instruction "
            f"`{stock.identifier}`, which compares the response with a reference and "
            "so requires a `rubric:` — name the judge under an input's `expected:` "
            "and give that input's rubric beside it"
        )
    if stock.rubric is RubricUse.NONE and form.rubric is not None:
        raise ContractConfigurationError(
            f"{where}: judge {judge.name!r} runs on the stock instruction "
            f"`{stock.identifier}`, which takes no rubric — remove the `rubric:`, or "
            "use a judge whose instruction reads one"
        )


def resolve_judges(
    declaration: ContractDeclaration, services: Mapping[str, ServiceDefinition] | None
) -> Mapping[str, Judge]:
    """The judges a contract names, each resolved and built once, by name.

    One judge per name for the whole run, however many forms name it: a
    judge keeps, across the run, whether it has yet answered.

    Raises:
        ContractConfigurationError: A ``judge:`` names no declared service,
            or a service of another type, or a stock instruction is used
            against its statement on the rubric.
    """
    judges: dict[str, Judge] = {}
    for where, form in _judged_forms(declaration):
        name = str(form.argument)
        if name not in judges:
            definition = _judge_definition(name, where, services or {})
            if definition.type.name == "decision-model":
                if any(isinstance(v, (FileInput, MessageParts)) for v in declaration.inputs):
                    raise ContractConfigurationError(
                        "a decision judge requires a text or JSON driving input"
                    )
                judges[name] = _decision_judge.DecisionJudge(name, definition.configuration)
                continue
            warning = stock_name_mismatch(name, definition.configuration)
            if warning is not None:
                print(f"warning: {warning}", file=sys.stderr)
            judges[name] = build_judge(name, definition.configuration)
        _refuse_stock_misuse(judges[name], form, where)
    return MappingProxyType(judges)


def judged_postcondition(
    declaration: FormDeclaration,
    judge: Judge,
    view: str,
    selection: tuple[str, str, Any, bool] | None,
) -> Postcondition:
    """A judged check: the named judge answers ``pass`` for the subject.

    The judge is sent the input that produced the response, the subject and
    the rubric when the input declares one. With no path the subject is the
    view's value; with a path it is the selection as **one** value — a
    single selected value as itself, several as one list — so a judged form
    costs one judge request per trial whatever the path selects.

    The check holds on ``pass`` and fails on ``fail``. When no judgement
    arrives, or the judge answers ``cannot-judge``, the check is undecided:
    never a failure of the service. Every result carries what the request
    came to — the judge's reasoning, or why no judgement arrived — for the
    run's records. A judge that cannot be used as configured leaves the
    check undecided and carries the defect, on which the run stops.

    ``selection`` is the compiled path — language, expression, compiled
    form, and whether the view's value type is verified per trial — or
    ``None`` for a form with no ``path:``.
    """
    rubric = declaration.rubric
    expression = selection[1] if selection is not None else None

    def check(subject: Any, driving_input: Any) -> PostconditionResult:
        obtained: Any | None = None
        if selection is not None:
            language, path, compiled, check_value_type = selection
            selected = path_selection(language, path, compiled, subject, check_value_type)
            if isinstance(selected, PostconditionResult):
                return selected
            subject = obtained = selected[0] if len(selected) == 1 else selected
        started = time.monotonic()
        try:
            judgement = judge.judge(driving_input, subject, rubric)
        except JudgeDefectError as defect:
            return PostconditionResult(
                passed=False,
                reason=f"judge {judge.name!r}: cannot be used as configured",
                obtained=obtained,
                undecided=UndecidedCause.JUDGE_UNDELIVERED.value,
                judge_report=JudgeReport(status=defect.status, message=defect.detail),
                defect=defect,
            )
        report = replace(_report(judgement), elapsed_ms=round((time.monotonic() - started) * 1000))
        if judgement.verdict is JudgementVerdict.PASS:
            return PostconditionResult(passed=True, obtained=obtained, judge_report=report)
        if judgement.verdict is JudgementVerdict.FAIL:
            return PostconditionResult(
                passed=False,
                reason=f"judge {judge.name!r} answered fail",
                obtained=obtained,
                judge_report=report,
            )
        cause = judgement.undecided_cause
        assert cause is not None
        return PostconditionResult(
            passed=False,
            reason=f"judge {judge.name!r}: {cause.value}",
            obtained=obtained,
            undecided=cause.value,
            judge_report=report,
        )

    name = f"judge {judge.name}"
    return Postcondition(
        name=f"{name} at {expression}" if expression is not None else name,
        check=check,
        view=view,
        path=expression,
        form="judge",
        expected=judge.name,
        takes_input=True,
        judge=judge.reference,
    )


def _report(judgement: Judgement) -> JudgeReport:
    """What one judge request came to, as the run's records keep it."""
    return JudgeReport(
        reasoning=judgement.reasoning,
        choice_cause=judgement.choice_cause,
        label=judgement.label,
        probability=judgement.probability,
        input_tokens=judgement.input_tokens,
        output_tokens=judgement.output_tokens,
        delivery_cause=(
            judgement.delivery_cause.value if judgement.delivery_cause is not None else None
        ),
        status=judgement.status,
        message=judgement.message,
        attempts=judgement.attempts,
    )
