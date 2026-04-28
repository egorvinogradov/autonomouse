"""Thin Claude client with structured-output via tool-use.

Each agent role calls `LLM.structured(...)` with a Pydantic schema as the
"output tool". Claude is forced to invoke that tool, and we parse its
arguments back into the model. This is more reliable than asking for raw
JSON in the prose response.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, TypeVar

from anthropic import Anthropic
from pydantic import BaseModel
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

T = TypeVar("T", bound=BaseModel)


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: "TokenUsage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


class LLM:
    def __init__(self, api_key: str, default_model: str = "claude-opus-4-7") -> None:
        self._client = Anthropic(api_key=api_key)
        self._default_model = default_model
        self.usage = TokenUsage()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=30),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def _create(self, **kwargs: Any) -> Any:
        # Newer Claude reasoning models (e.g. claude-opus-4-7) reject `temperature`.
        # Try once; if the API complains about temperature, retry without it.
        try:
            return self._client.messages.create(**kwargs)
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if "temperature" in msg and "deprecated" in msg and "temperature" in kwargs:
                kwargs.pop("temperature", None)
                return self._client.messages.create(**kwargs)
            raise

    def chat(
        self,
        *,
        system: str,
        user: str,
        model: str | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.2,
    ) -> str:
        resp = self._create(
            model=model or self._default_model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        self.usage.add(TokenUsage(resp.usage.input_tokens, resp.usage.output_tokens))
        text_parts = [b.text for b in resp.content if getattr(b, "type", None) == "text"]
        return "".join(text_parts)

    def structured(
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        tool_name: str = "emit",
        tool_description: str = "Emit the structured response.",
        model: str | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.2,
    ) -> T:
        """Force Claude to call a tool whose schema is `schema`, return parsed model."""
        json_schema = schema.model_json_schema()
        tool = {
            "name": tool_name,
            "description": tool_description,
            "input_schema": _normalize_schema(json_schema),
        }
        resp = self._create(
            model=model or self._default_model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=system,
            tools=[tool],
            tool_choice={"type": "tool", "name": tool_name},
            messages=[{"role": "user", "content": user}],
        )
        self.usage.add(TokenUsage(resp.usage.input_tokens, resp.usage.output_tokens))
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool_name:
                return schema.model_validate(block.input)
        raise RuntimeError(
            f"Claude did not call the '{tool_name}' tool. Raw response: {resp.content!r}"
        )


def _normalize_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Anthropic's tool-use schema rejects `$defs`/`$ref` cycles in some shapes.

    We dereference local $refs into inlined schemas. Keeps the resulting
    schema self-contained and Anthropic-friendly.
    """
    defs = schema.pop("$defs", {}) or schema.pop("definitions", {})

    def deref(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node and node["$ref"].startswith("#/$defs/"):
                key = node["$ref"].split("/")[-1]
                target = defs.get(key, {})
                return deref(json.loads(json.dumps(target)))
            return {k: deref(v) for k, v in node.items()}
        if isinstance(node, list):
            return [deref(v) for v in node]
        return node

    return deref(schema)
