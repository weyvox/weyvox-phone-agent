"""A tool: something the brain can do, described for the model and carried out by the program."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

RESULT_LIMIT = 8000  # characters of a result the model gets to see


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    run: Callable[..., Awaitable[str]]
    properties: dict[str, dict] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    whole_schema: dict | None = None  # a schema from elsewhere, used as it is

    @property
    def schema(self) -> dict:
        if self.whole_schema is not None:
            return self.whole_schema
        return {"type": "object", "properties": self.properties, "required": list(self.required)}


async def use(tools: list[Tool], name: str, arguments: dict[str, Any]) -> str:
    """Run a tool. A failure is a result too: the model must hear about it instead of guessing."""
    tool = next((tool for tool in tools if tool.name == name), None)
    if tool is None:
        return f"There is no tool called {name}."
    if missing := [key for key in tool.schema.get("required") or [] if key not in arguments]:
        return f"Not done: {', '.join(missing)} is missing."
    try:
        if tool.whole_schema is None:
            arguments = {key: value for key, value in arguments.items() if key in tool.properties}
            result = await tool.run(**arguments)
        else:
            result = await tool.run(arguments)
    except Exception as error:  # noqa: BLE001 - whatever went wrong, the conversation goes on
        log.warning("tool %s failed: %s", name, type(error).__name__)
        return f"Not done: the tool failed ({error or type(error).__name__})."
    if len(result) > RESULT_LIMIT:
        result = result[:RESULT_LIMIT] + "\n(the rest was cut)"
    return result
