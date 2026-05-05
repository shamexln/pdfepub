from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from babeldoc.translator.translator import BaseTranslator


@dataclass
class ProviderConfig:
    provider_key: str
    model: str
    base_url: str | None = None
    api_key: str | None = None
    lang_in: str = "en"
    lang_out: str = "zh"
    reasoning_effort: str | None = None
    ignore_cache: bool = False
    extra: dict = field(default_factory=dict)


ProviderFactory = Callable[[ProviderConfig], BaseTranslator]


class ProviderRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}

    def register(self, key: str, factory: ProviderFactory) -> None:
        if key in self._factories:
            raise ValueError(f"Provider '{key}' already registered")
        self._factories[key] = factory

    def build(self, config: ProviderConfig) -> BaseTranslator:
        if config.provider_key not in self._factories:
            raise KeyError(
                f"Unknown provider '{config.provider_key}'. "
                f"Available: {sorted(self._factories)}"
            )
        return self._factories[config.provider_key](config)

    def keys(self) -> list[str]:
        return sorted(self._factories)


registry = ProviderRegistry()


def build_translator(config: ProviderConfig) -> BaseTranslator:
    _ensure_builtins_registered()
    return registry.build(config)


_BUILTINS_REGISTERED = False


def _ensure_builtins_registered() -> None:
    global _BUILTINS_REGISTERED
    if _BUILTINS_REGISTERED:
        return
    from pdfepub_backend.providers.openai_provider import build_openai_translator
    from pdfepub_backend.providers.anthropic_provider import build_anthropic_translator

    registry.register("openai", build_openai_translator)
    registry.register("anthropic", build_anthropic_translator)
    _BUILTINS_REGISTERED = True
