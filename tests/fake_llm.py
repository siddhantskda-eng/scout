"""A scripted stand-in for the OpenAI client: no network, deterministic."""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any


class Item(SimpleNamespace):
    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def call(name: str, args: dict[str, Any], call_id: str) -> Item:
    return Item(type="function_call", name=name, arguments=json.dumps(args), call_id=call_id,
                id=f"fc_{call_id}", status="completed")


def response(output: list[Item] | None = None, parsed: Any = None, *, inp: int = 1000,
             out: int = 100, cached: int = 0, status: str = "completed",
             refusal: str | None = None) -> SimpleNamespace:
    output = list(output or [])
    if refusal:
        output.append(Item(type="message", content=[SimpleNamespace(type="refusal",
                                                                   refusal=refusal)]))
    return SimpleNamespace(
        output=output, output_parsed=parsed, status=status,
        incomplete_details=SimpleNamespace(reason="max_output_tokens") if status == "incomplete"
        else None,
        usage=SimpleNamespace(input_tokens=inp, output_tokens=out,
                              input_tokens_details=SimpleNamespace(cached_tokens=cached)),
    )


class FakeResponses:
    """`create` replays a script of responses (or a function of the call kwargs);
    `parse` calls `parse_fn(kwargs)`."""

    def __init__(self, script: list[Any] | None = None,
                 parse_fn: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self.script = list(script or [])
        self.parse_fn = parse_fn
        self.create_calls: list[dict[str, Any]] = []
        self.parse_calls: list[dict[str, Any]] = []

    async def create(self, **kw: Any) -> Any:
        self.create_calls.append({**kw, "input": list(kw.get("input", []))})  # snapshot
        nxt = self.script.pop(0)
        return nxt(kw) if callable(nxt) else nxt

    async def parse(self, **kw: Any) -> Any:
        self.parse_calls.append(kw)
        assert self.parse_fn is not None, "unexpected parse call"
        return self.parse_fn(kw)


class FakeClient:
    def __init__(self, responses: FakeResponses) -> None:
        self.responses = responses
