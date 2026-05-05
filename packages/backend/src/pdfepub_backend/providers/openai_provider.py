from __future__ import annotations

import logging

import openai
from babeldoc.translator.translator import OpenAITranslator
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from pdfepub_backend.providers.base import ProviderConfig

logger = logging.getLogger(__name__)

_REASONING_MODEL_PREFIXES = ("o1", "o3", "o4", "gpt-5")


def _is_reasoning_model(model: str) -> bool:
    m = model.lower()
    return any(m.startswith(p) for p in _REASONING_MODEL_PREFIXES)


class ReasoningOpenAITranslator(OpenAITranslator):
    """OpenAI translator that handles reasoning-model API quirks:
      - max_tokens → max_completion_tokens
      - reasoning_effort is a top-level kwarg (not extra_body.reasoning.effort)
      - temperature is silently dropped for reasoning models
    """

    name = "openai"

    def __init__(
        self,
        lang_in: str,
        lang_out: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        ignore_cache: bool = False,
        reasoning_effort: str | None = None,
    ) -> None:
        self._reasoning_model = _is_reasoning_model(model)
        super().__init__(
            lang_in=lang_in,
            lang_out=lang_out,
            model=model,
            base_url=base_url,
            api_key=api_key,
            ignore_cache=ignore_cache,
            send_temperature=not self._reasoning_model,
            reasoning=reasoning_effort,
        )
        if self._reasoning_model and reasoning_effort:
            self.add_cache_impact_parameters("reasoning_effort", reasoning_effort)

    def _build_request_options(self) -> dict:
        options: dict = {}
        if self.send_temperature:
            options.update(self.options)
        if self.reasoning:
            options["reasoning_effort"] = self.reasoning
        return options

    @retry(
        retry=retry_if_exception_type(openai.RateLimitError),
        stop=stop_after_attempt(100),
        wait=wait_exponential(multiplier=1, min=1, max=15),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
    def do_translate(self, text: str, rate_limit_params: dict | None = None) -> str:
        options = self._build_request_options()
        response = self.client.chat.completions.create(
            model=self.model,
            **options,
            messages=self.prompt(text),
        )
        self.update_token_count(response)
        return response.choices[0].message.content.strip()

    @retry(
        retry=retry_if_exception_type(openai.RateLimitError),
        stop=stop_after_attempt(100),
        wait=wait_exponential(multiplier=1, min=1, max=15),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
    def do_llm_translate(
        self, text: str | None, rate_limit_params: dict | None = None
    ) -> str | None:
        if text is None:
            return None
        options = self._build_request_options()
        if self.enable_json_mode_if_requested and rate_limit_params and rate_limit_params.get(
            "request_json_mode", False
        ):
            options["response_format"] = {"type": "json_object"}

        kwargs: dict = {}
        if self._reasoning_model:
            kwargs["max_completion_tokens"] = 2048
        else:
            kwargs["max_tokens"] = 2048

        response = self.client.chat.completions.create(
            model=self.model,
            **options,
            **kwargs,
            messages=[{"role": "user", "content": text}],
        )
        self.update_token_count(response)
        return response.choices[0].message.content.strip()


def build_openai_translator(config: ProviderConfig) -> ReasoningOpenAITranslator:
    return ReasoningOpenAITranslator(
        lang_in=config.lang_in,
        lang_out=config.lang_out,
        model=config.model,
        base_url=config.base_url,
        api_key=config.api_key,
        ignore_cache=config.ignore_cache,
        reasoning_effort=config.reasoning_effort,
    )
