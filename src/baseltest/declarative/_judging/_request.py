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
