"""The request a judge is sent: a fixed text and one JSON object of strings.

Per trial and per judged form, the judge's own instruction is the system
message, unchanged, and the user message is the fixed explanatory text, a
blank line, and one JSON object with the fields ``input`` (what was sent to
the service being assessed), ``response`` (what is being assessed) and,
only when the contract declares one for that input, ``rubric``.

Every field is a string. A value that is not plain text — a JSON response,
a path selection that is an object or a list, an input that is a list of
arguments — is given as its JSON text inside the string. A response
therefore cannot close its own field or pass for part of the request.
"""

import json
import re
from typing import Any

from ._material import fixed_request_text


def as_text(value: Any) -> str:
    """A value as a judge reads it: text as itself, anything else as its JSON text.

    A list of arguments (carried as a tuple) is a JSON array. A value JSON
    cannot express is given by its ``str``.
    """
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def judge_request(input_text: str, response_text: str, rubric: str | None = None) -> str:
    """The user message of one judge request.

    The object's keys stand in the order input, response, rubric. An absent
    rubric is an absent field, never ``null``.
    """
    material = {"input": input_text, "response": response_text}
    if rubric is not None:
        material["rubric"] = rubric
    rendered = json.dumps(material, indent=2, ensure_ascii=False)
    return f"{fixed_request_text()}\n\n{rendered}"


# One token of a request template: an escaped pair of braces, a placeholder,
# or a pair of braces that begins neither.
_TEMPLATE_TOKEN = re.compile(r"\\\{\{|\{\{[ \t]*([a-z]*)[ \t]*\}\}|\{\{")
_ESCAPED_BRACES = "\\{{"
_PLACEHOLDERS = ("input", "response", "rubric")


def template_refusal(template: str) -> str | None:
    """Why a judge's request template is refused, or ``None`` for one that is not.

    The placeholders are ``{{input}}``, ``{{response}}`` and ``{{rubric}}``,
    with optional spaces or tabs inside the braces. ``\\{{`` writes the two
    braces literally. Any other ``{{`` is refused, and so is a template with
    no ``{{response}}``: a judge that is not shown the response judges
    nothing.
    """
    names = set()
    for token in _TEMPLATE_TOKEN.finditer(template):
        if token.group(0) == _ESCAPED_BRACES:
            continue
        if token.group(1) not in _PLACEHOLDERS:
            at = template[token.start() : token.start() + 24].splitlines()[0]
            return (
                f"`{at}` begins no placeholder — the placeholders are "
                "`{{input}}`, `{{response}}` and `{{rubric}}`, and `\\{{` writes two "
                "literal braces"
            )
        names.add(token.group(1))
    if "response" not in names:
        return (
            "it has no `{{response}}` placeholder — a judge that is not shown the "
            "response judges nothing"
        )
    return None


def template_reads_rubric(template: str) -> bool:
    """Whether a request template has a ``{{rubric}}`` placeholder."""
    return any(token.group(1) == "rubric" for token in _TEMPLATE_TOKEN.finditer(template))


def render_template(
    template: str, input_text: str, response_text: str, rubric: str | None = None
) -> str:
    """The user message of one judge request, from the judge's own template.

    The template is the whole message. It is read once from left to right
    and a replaced value is never read again, so placeholder syntax inside
    an input or a response is ordinary text. A value is inserted exactly as
    given; an absent rubric is the empty string.
    """
    values = {"input": input_text, "response": response_text, "rubric": rubric or ""}

    def replacement(token: re.Match[str]) -> str:
        if token.group(0) == _ESCAPED_BRACES:
            return "{{"
        return values[token.group(1)]

    return _TEMPLATE_TOKEN.sub(replacement, template)


def judge_message(
    template: str | None, input_text: str, response_text: str, rubric: str | None = None
) -> str:
    """The user message a judge is sent: its own template's, or the default layout's."""
    if template is None:
        return judge_request(input_text, response_text, rubric)
    return render_template(template, input_text, response_text, rubric)
