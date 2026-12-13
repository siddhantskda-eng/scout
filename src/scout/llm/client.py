"""Thin wrapper over the official OpenAI SDK (Responses API). Nothing else imports `openai`.

- `parse`: one structured-output call (`responses.parse(..., text_format=Schema)`).
- `agent`: a function-calling loop with read-only tools, ended by a submit tool whose
  arguments are the output schema.
- `web_search`: one call with OpenAI's built-in web search tool; returns the answer text
  and the source URLs. Each search adds `tool_prices_usd_per_1k_calls.web_search` / 1000.
Every call writes an `llm_call` row and adds its cost to the run; a run over
`limits.max_usd_per_run` raises BudgetExceeded before the next call.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlmodel import Session

from scout.db.models import LLMCall
from scout.llm.prompts import Prompt
from scout.log import get_logger
from scout.settings import Settings

T = TypeVar("T", bound=BaseModel)

SDK_MAX_RETRIES = 3  # the SDK retries 429, 5xx and timeouts with jittered backoff


class Tier(StrEnum):
    SMALL = "small"
    BALANCED = "balanced"


class LLMError(Exception):
    pass


class LLMNotConfigured(LLMError):
    pass


class LLMRefusal(LLMError):
    pass


class LLMIncomplete(LLMError):
    pass


class BudgetExceeded(LLMError):
    pass


@dataclass
class Tool:
    """A read-only function tool. `handler` gets the parsed JSON arguments."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[str]]


@dataclass
class WebResult:
    """A web search answer: text (untrusted) and the URLs it consulted or cited."""

    text: str
    urls: list[str]
    searches: int


def clean_url(url: str) -> str:
    """Drop the utm_* parameters OpenAI adds to cited links."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")]
    return urlunsplit(parts._replace(query=urlencode(query)))


class _Responses(Protocol):
    async def parse(self, **kw: Any) -> Any: ...
    async def create(self, **kw: Any) -> Any: ...


class _Client(Protocol):
    @property
    def responses(self) -> _Responses: ...


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    from openai.lib._pydantic import to_strict_json_schema

    return dict(to_strict_json_schema(model))


# Set by the runner around each stage item; asyncio tasks each get their own copy.
current_item: ContextVar[str | None] = ContextVar("current_item", default=None)


class LLM:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        *,
        run_id: int | None = None,
        stage: str | None = None,
        client: Any = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.run_id = run_id
        self.stage = stage
        self._client: Any = client
        self.log = get_logger(run_id=run_id, stage=stage, component="llm")

    # --- setup ----------------------------------------------------------

    @staticmethod
    def configured(settings: Settings) -> str | None:
        """None if usable, else a human-readable reason."""
        key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
        if not key:
            return "OPENAI_API_KEY is not set (add it to .env)"
        if not settings.models.small or not settings.models.balanced:
            return "models.small / models.balanced are not set in config.yaml"
        return None

    def ready(self) -> str | None:
        """None when calls can be made (configured, or a client was injected)."""
        return None if self._client is not None else self.configured(self.settings)

    @property
    def client(self) -> _Client:
        if self._client is None:
            reason = self.configured(self.settings)
            if reason:
                raise LLMNotConfigured(reason)
            from openai import AsyncOpenAI

            assert self.settings.openai_api_key is not None
            self._client = AsyncOpenAI(
                api_key=self.settings.openai_api_key.get_secret_value(),
                max_retries=SDK_MAX_RETRIES,
                timeout=120,
            )
        client: _Client = self._client
        return client

    def model(self, tier: Tier) -> str:
        name = getattr(self.settings.models, tier.value)
        if not name:
            raise LLMNotConfigured(f"models.{tier.value} is not set in config.yaml")
        return str(name)

    # --- public API -----------------------------------------------------

    async def parse(
        self,
        *,
        tier: Tier,
        prompt: Prompt,
        input: str,
        schema: type[T],
        max_output_tokens: int = 2000,
    ) -> T:
        model = self.model(tier)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": prompt.text},
            {"role": "user", "content": input},
        ]
        for attempt in range(2):  # one retry on a schema validation error
            self._check_budget()
            t0 = time.monotonic()
            try:
                resp = await self.client.responses.parse(
                    model=model, input=messages, text_format=schema,
                    max_output_tokens=max_output_tokens, prompt_cache_key=prompt.name,
                )
            except ValidationError as exc:
                if attempt:
                    raise
                messages.append({"role": "user", "content":
                                 f"Your last output failed validation: {exc}. Try again."})
                continue
            self._record(model, prompt, resp, t0)
            self._raise_for_status(resp)
            parsed = getattr(resp, "output_parsed", None)
            if parsed is None:
                raise LLMIncomplete("no parsed output")
            return parsed  # type: ignore[no-any-return]
        raise AssertionError("unreachable")

    async def agent(
        self,
        *,
        tier: Tier,
        prompt: Prompt,
        input: str,
        tools: list[Tool],
        schema: type[T],
        submit_name: str = "submit",
        submit_description: str = "Submit the final answer. Ends the task.",
        max_steps: int = 6,
        max_output_tokens: int = 4000,
    ) -> T:
        """Run tools until the model calls `submit_name` (or the step cap forces it)."""
        model = self.model(tier)
        specs = [
            {"type": "function", "name": t.name, "description": t.description,
             "parameters": t.parameters, "strict": True}
            for t in tools
        ]
        specs.append({"type": "function", "name": submit_name, "description": submit_description,
                      "parameters": strict_schema(schema), "strict": True})
        handlers = {t.name: t for t in tools}
        items: list[Any] = [
            {"role": "system", "content": prompt.text},
            {"role": "user", "content": input},
        ]
        for step in range(max_steps):
            last = step == max_steps - 1
            tool_choice: Any = {"type": "function", "name": submit_name} if last else "required"
            self._check_budget()
            t0 = time.monotonic()
            resp = await self.client.responses.create(
                model=model, input=items, tools=specs, tool_choice=tool_choice,
                parallel_tool_calls=False, max_output_tokens=max_output_tokens,
                prompt_cache_key=prompt.name,
            )
            self._record(model, prompt, resp, t0)
            self._raise_for_status(resp)
            calls = [o for o in resp.output if getattr(o, "type", None) == "function_call"]
            items += [o.to_dict() for o in resp.output]
            if not calls:
                items.append({"role": "user", "content": "Call a tool or submit your answer."})
                continue
            for call in calls:
                if call.name == submit_name:
                    try:
                        return schema.model_validate_json(call.arguments)
                    except ValidationError as exc:
                        out = f"Invalid submission: {exc}. Fix it and submit again."
                elif call.name in handlers:
                    try:
                        args = json.loads(call.arguments or "{}")
                        out = await handlers[call.name].handler(args)
                    except Exception as exc:  # tool errors go back to the model
                        out = f"Tool error: {type(exc).__name__}: {exc}"
                else:
                    out = f"Unknown tool {call.name}."
                items.append({"type": "function_call_output", "call_id": call.call_id,
                              "output": out})
        raise LLMIncomplete(f"agent did not submit within {max_steps} steps")

    async def web_search(
        self,
        *,
        tier: Tier,
        prompt: Prompt,
        query: str,
        blocked_domains: list[str] | None = None,
        country: str | None = None,
        max_output_tokens: int = 800,
    ) -> WebResult:
        """One response with OpenAI's built-in `web_search` tool (search is required)."""
        model = self.model(tier)
        tool: dict[str, Any] = {"type": "web_search", "search_context_size": "low"}
        if blocked_domains:
            tool["filters"] = {"blocked_domains": blocked_domains[:100]}
        if country:
            tool["user_location"] = {"type": "approximate", "country": country}
        self._check_budget()
        t0 = time.monotonic()
        resp = await self.client.responses.create(
            model=model,
            input=[{"role": "system", "content": prompt.text},
                   {"role": "user", "content": query}],
            tools=[tool], tool_choice="required", include=["web_search_call.action.sources"],
            max_output_tokens=max_output_tokens, prompt_cache_key=prompt.name,
        )
        searches = sum(1 for o in resp.output if getattr(o, "type", None) == "web_search_call")
        fee = searches * self.settings.tool_prices_usd_per_1k_calls.get("web_search", 0.0) / 1000
        self._record(model, prompt, resp, t0, extra_usd=fee)
        self._raise_for_status(resp)
        texts: list[str] = []
        urls: list[str] = []
        for o in resp.output:
            if getattr(o, "type", None) == "web_search_call":
                action = getattr(o, "action", None)
                urls += [str(u) for x in (getattr(action, "sources", None) or [])
                         if (u := getattr(x, "url", None))]
            for part in getattr(o, "content", None) or []:
                if getattr(part, "type", None) == "output_text":
                    texts.append(str(part.text))
                    urls += [str(a.url) for a in (getattr(part, "annotations", None) or [])
                             if getattr(a, "type", None) == "url_citation"]
        text_out = "\n".join(texts)
        urls += re.findall(r"https?://[^\s)\]>\"']+", text_out)
        uniq = list(dict.fromkeys(clean_url(u) for u in urls if u.startswith("http")))
        return WebResult(text=text_out, urls=uniq, searches=searches)

    # --- internals --------------------------------------------------------

    @staticmethod
    def _raise_for_status(resp: Any) -> None:
        for item in getattr(resp, "output", None) or []:
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", None) == "refusal":
                    raise LLMRefusal(getattr(part, "refusal", "refused"))
        if getattr(resp, "status", None) == "incomplete":
            details = getattr(resp, "incomplete_details", None)
            raise LLMIncomplete(str(getattr(details, "reason", details) or "incomplete"))

    def cost(self, model: str, input_tokens: int, cached: int, output_tokens: int) -> float:
        price = self.settings.prices_usd_per_1m_tokens.get(model)
        if price is None:
            self.log.warning("no_price_for_model", model=model)
            return 0.0
        cached_rate = price.cached_input if price.cached_input is not None else price.input
        fresh = max(input_tokens - cached, 0)
        return (fresh * price.input + cached * cached_rate + output_tokens * price.output) / 1e6

    def _record(self, model: str, prompt: Prompt, resp: Any, t0: float,
                extra_usd: float = 0.0) -> None:
        usage = getattr(resp, "usage", None)
        inp = int(getattr(usage, "input_tokens", 0) or 0)
        out = int(getattr(usage, "output_tokens", 0) or 0)
        details = getattr(usage, "input_tokens_details", None)
        cached = int(getattr(details, "cached_tokens", 0) or 0)
        cost = self.cost(model, inp, cached, out) + extra_usd  # extra: built-in tool fees
        with Session(self.engine) as s:
            s.add(LLMCall(run_id=self.run_id, stage=self.stage, item_key=current_item.get(),
                          model=model,
                          prompt_version=prompt.version, input_tokens=inp, output_tokens=out,
                          cost_usd=cost, latency_ms=int((time.monotonic() - t0) * 1000)))
            if self.run_id is not None:
                s.connection().execute(
                    text("UPDATE run SET cost_usd = cost_usd + :c, input_tokens = input_tokens"
                         " + :i, output_tokens = output_tokens + :o WHERE id = :r"),
                    {"c": cost, "i": inp, "o": out, "r": self.run_id},
                )
                if self.stage:
                    s.connection().execute(
                        text("UPDATE run_stage SET cost_usd = cost_usd + :c "
                             "WHERE run_id = :r AND stage = :s"),
                        {"c": cost, "r": self.run_id, "s": self.stage},
                    )
            s.commit()

    def run_cost(self) -> float:
        if self.run_id is None:
            return 0.0
        with self.engine.connect() as conn:
            v = conn.execute(text("SELECT cost_usd FROM run WHERE id = :r"),
                             {"r": self.run_id}).scalar()
        return float(v or 0.0)

    def _check_budget(self) -> None:
        limit = self.settings.limits.max_usd_per_run
        spent = self.run_cost()
        if limit and spent >= limit:
            raise BudgetExceeded(f"run cost USD {spent:.2f} reached the limit of {limit:.2f}")
