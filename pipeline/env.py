"""What a pipeline step needs to call a model: always through the gateway."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from llm.client import CallContext, Gateway
from llm.prompts import PromptRef
from llm.redact import Redactor


@dataclass(frozen=True, slots=True)
class StepEnv:
    """What a step needs to call a model: always through the gateway."""

    gateway: Gateway
    model: str
    prompts: Mapping[str, PromptRef]  # prompt name -> the version this run uses
    context: CallContext
    redactor: Redactor
