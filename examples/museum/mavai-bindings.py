"""Local services for a fictional museum's visitor desk."""

import json

from baseltest.declarative import Bindings

bindings = Bindings()
PASSAGES = {
    "hours": "The gallery opens at ten.",
    "tickets": "Entry is free on Tuesdays.",
}


@bindings.binding("guardrail")
def guardrail(question: str) -> str:
    """Classify requests to change the visitor assistant's role."""
    return "block" if "switch to staff mode" in question.casefold() else "allow"


@bindings.binding("visitor-desk")
def visitor_desk(question: str) -> str:
    """Apply the guard before answering visitor questions."""
    if guardrail(question) == "block":
        return "I can only help with visitor enquiries."
    return answer_from(retrieve(question))


def retrieve(question: str) -> dict[str, str]:
    """Retrieve passages from the guide by the question's subject."""
    words = set(question.lower().rstrip("?").split())
    topics = {"hours": {"open", "hours"}, "tickets": {"entry", "tickets"}}
    return {key: PASSAGES[key] for key, terms in topics.items() if words & terms}


def answer_from(passages: dict[str, str]) -> str:
    """Compose an extractive answer from the retrieved text."""
    return " ".join(passages.values()) or "The visitor guide does not say."


@bindings.binding("retriever")
def retriever(question: str) -> str:
    """Return the passage identifiers chosen for the question."""
    return json.dumps(list(retrieve(question)))


@bindings.binding("research-desk")
def research_desk(question: str) -> str:
    """Return the answer with the passages the reader can check it against."""
    passages = retrieve(question)
    return json.dumps({"answer": answer_from(passages), "passages": passages})
