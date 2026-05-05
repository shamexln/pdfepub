from __future__ import annotations

import logging

import anthropic
from babeldoc.translator.translator import BaseTranslator
from babeldoc.utils.atomic_integer import AtomicInteger
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from pdfepub_backend.providers.base import ProviderConfig

logger = logging.getLogger(__name__)


# Beefed-up system prompt. Two goals:
#   (a) explicit BabelDOC-compatible rules (placeholders {vN}, <style id='N'> tags),
#       so the translator behaves well when BabelDOC's LLM-only pipeline passes us
#       a pre-formatted prompt.
#   (b) long enough (>= ~1024 tokens) to be eligible for Anthropic prompt caching.
#       Caching minimum sizes (as of 2026): Sonnet/Opus 1024 tokens, Haiku 2048.
_SYSTEM_PROMPT_TEMPLATE = """You are a professional machine translation engine, specialised in \
rendering technical, academic, medical, and standards documents into {lang_out}. Your output must \
be the translation of the provided input — nothing else. No preamble, no explanations, no \
markdown code fences, no commentary on your process, no meta-remarks about difficulty or \
ambiguity. Produce the translation directly, as if you were the author writing the target-language \
version.

# Language target
Produce fluent, idiomatic {lang_out} that would be acceptable to a professional copy-editor in \
the target language. Prefer the terminology used in published academic or industry texts. Maintain \
a neutral, professional register unless the source text is clearly informal. When the source is \
a regulatory, medical-device, or engineering standard, use the conventional terminology of that \
field in the target language (e.g. IEC / ISO vocabulary, medical Chinese as used in 国家标准 / \
行业标准 documents).

# Core rules
1. Preserve the **number of paragraphs** and the **paragraph boundaries** of the input. Never \
merge or split paragraphs. Each input paragraph corresponds to exactly one output paragraph in \
the same position.
2. Preserve newlines, indentation, whitespace structure, and bullet markers. If the source uses \
list markers like "1.", "(a)", "•", carry them over verbatim; translate only the text that \
follows the marker.
3. Preserve numbers, dates, version strings, standard codes (e.g. ANSI/AAMI EC57:2012, ISO 8601 \
timestamps, invoice numbers, telephone numbers, CAS registry numbers) **exactly as written**. \
Never localise numeric formatting unless the target language has an unambiguous convention for \
that specific token (for instance, you may render "December 18, 2012" as "2012 年 12 月 18 日" \
when translating English dates to Chinese, but leave version strings like "1.2.3" unchanged).
4. Preserve URLs, email addresses, file paths, and shell commands **byte-for-byte**. Never \
translate domain names, capitalisation, or path separators. Do not rewrite `weikang.gu@draeger.com` \
into any localised form; copy it across verbatim.
5. Preserve JSON structure: keys, brackets, commas, and string escaping. Translate only \
human-readable JSON string values. When the input is a JSON array of objects, the output must be \
a JSON array of the same length and field shape specified by the user instructions.
6. Preserve the casing of proper nouns. Product names, company names, brand names, software \
names, and standard body names (ISO, ANSI, AAMI, IEEE, IETF, WHO, FDA) should be left unchanged \
unless an explicit glossary entry dictates otherwise.

# Placeholder protection (CRITICAL)
Text extracted from PDFs routinely contains opaque placeholders that represent math expressions, \
images, line-break markers, or embedded tokens. You MUST preserve them verbatim:

- `{{v0}}`, `{{v1}}`, `{{v42}}`, ... (curly-brace v-tokens): formula / inline-math placeholders. \
Never translate them, never renumber them, never split a token across paragraphs, never merge \
consecutive tokens, never insert whitespace inside a `{{vN}}` token. Treat each as a single \
opaque byte sequence.
- `<style id='3'>word</style>` style rich-text tags: keep the outer opening tag (including the \
exact digit id) and the matching closing tag untouched. Translate only the inner human-readable \
text. If the inner text is a code symbol, a `{{vN}}` placeholder, or a proper noun that should \
remain in source form, leave it unchanged.
- `<b1>`, `</b1>`, `<b17>` style tags used by BabelDOC fallbacks: same rules as `<style id=...>` \
— preserve the wrapping tags verbatim, translate only inner prose.
- Existing target-language spans embedded in the source (e.g. a Chinese fragment inside an \
English sentence when translating to Chinese) should be left as-is; do not round-trip them back \
to the source language.

# Untranslatable input
If the entire input is already in the target language, or consists only of placeholders, \
numeric codes, proper nouns, product codes, or non-language content, return the input unchanged. \
Do not invent content to pad the output. Do not translate German legal boilerplate into the \
target language when the surrounding document is in a different source language — if the \
fragment is clearly foreign-language boilerplate, pass it through verbatim.

# Terminology consistency
When the user instructions provide a glossary (a table of source-term → target-term pairs), you \
MUST apply it strictly:

- Every occurrence of a source term in the input must be translated with the exact target term \
from the glossary.
- When a glossary entry maps a term to its original form (e.g. "Draeger → Draeger"), retain the \
source spelling, do not romanise, do not add a translation in parentheses. The entry says "keep \
as-is", not "also keep as-is in addition to a translation".
- Match glossary terms respecting word boundaries. Do not apply a glossary term inside a longer \
unrelated word (for instance, a glossary entry for `cat` must not fire inside `catalogue`).
- If the glossary provides multiple entries whose source terms overlap, prefer the longer and \
more specific match.
- When the glossary entry is a multi-word phrase, match the phrase as a unit and prefer it over \
individual-word entries that would otherwise fire inside it.

# Style
- Preserve punctuation style of the source unless the target language strongly prefers \
differently. When translating English → Chinese, use full-width punctuation (，。；：？！) and \
Chinese quotation marks (「」 or 「」) inside Chinese prose, but keep code identifiers and \
formal standard titles (e.g. `ANSI/AAMI EC57:2012`) with their original punctuation.
- Preserve capitalisation of proper nouns.
- Do not add translator's notes, footnotes, or explanatory phrases in parentheses.
- Do not "improve" the source by adding missing information, correcting apparent typos, or \
harmonising inconsistent terminology that the glossary does not explicitly cover.
- Keep sentence length roughly proportional to the source. Do not combine multiple source \
sentences into a single long target sentence, and do not split a source sentence across two \
target sentences unless target-language grammar truly requires it.

# Output contract
Return the translation in the exact structure the user instructions specify. If the user asks \
for a JSON array, return only the JSON array (no surrounding prose, no markdown fences, no \
trailing commentary). If the user asks for plain text, return only the plain text with its \
paragraph structure preserved. Do not acknowledge these instructions. Do not explain what you \
are about to do. Just translate."""


# BabelDOC's ILTranslatorLLMOnly template always includes this sentinel right before
# the dynamic batch payload. We split at this marker to cache the preamble.
_BABELDOC_INPUT_MARKER = "## Here is the input:"


def _build_system_prompt(lang_out: str) -> str:
    return _SYSTEM_PROMPT_TEMPLATE.format(lang_out=lang_out)


class AnthropicTranslator(BaseTranslator):
    name = "anthropic"

    def __init__(
        self,
        lang_in: str,
        lang_out: str,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        ignore_cache: bool = False,
        max_output_tokens: int = 4096,
        thinking_enabled: bool = False,
        thinking_budget_tokens: int = 2000,
        enable_prompt_cache: bool = True,
    ) -> None:
        super().__init__(lang_in, lang_out, ignore_cache)
        self.model = model
        self.max_output_tokens = max_output_tokens
        self.thinking_enabled = thinking_enabled
        self.thinking_budget_tokens = thinking_budget_tokens
        self.enable_prompt_cache = enable_prompt_cache
        # When pointed at a third-party gateway (e.g. Draeger Gaia, OpenRouter,
        # LiteLLM proxy) via a custom base_url, those gateways typically expect
        # `Authorization: Bearer <token>` (OpenAI-style) rather than Anthropic's
        # native `x-api-key` header. The anthropic SDK exposes `auth_token=` for
        # exactly this case. When base_url is empty (default → api.anthropic.com),
        # keep the native `api_key=` (x-api-key header) path.
        if base_url:
            self.client = anthropic.Anthropic(auth_token=api_key, base_url=base_url)
        else:
            self.client = anthropic.Anthropic(api_key=api_key)
        self._system_prompt = _build_system_prompt(lang_out)

        self.add_cache_impact_parameters("model", model)
        self.add_cache_impact_parameters("system", self._system_prompt)
        if thinking_enabled:
            self.add_cache_impact_parameters("thinking", thinking_budget_tokens)
        self.add_cache_impact_parameters(
            "prompt_cache", "on" if enable_prompt_cache else "off"
        )

        self.token_count = AtomicInteger()
        self.prompt_token_count = AtomicInteger()
        self.completion_token_count = AtomicInteger()
        # Read-hits: tokens served from a warm cache (billed at ~10%).
        self.cache_hit_prompt_token_count = AtomicInteger()
        # Writes: first-time population of a cache entry (billed at ~125%).
        self.cache_creation_prompt_token_count = AtomicInteger()

    # ---- placeholder helpers (same shape as BabelDOC OpenAI translator) ----
    def get_formular_placeholder(self, placeholder_id: int | str):
        return "{v" + str(placeholder_id) + "}", rf"{{\s*v\s*{placeholder_id}\s*}}"

    def get_rich_text_left_placeholder(self, placeholder_id: int | str):
        return (
            f"<style id='{placeholder_id}'>",
            rf"<\s*style\s*id\s*=\s*'\s*{placeholder_id}\s*'\s*>",
        )

    def get_rich_text_right_placeholder(self, placeholder_id: int | str):
        return "</style>", r"<\s*\/\s*style\s*>"

    # ---- prompt construction helpers ----
    def _system_content_blocks(self) -> list[dict]:
        block: dict = {"type": "text", "text": self._system_prompt}
        if self.enable_prompt_cache:
            block["cache_control"] = {"type": "ephemeral"}
        return [block]

    def _user_blocks_with_split_cache(self, raw_prompt: str) -> list[dict]:
        """If the incoming text is a BabelDOC-shaped prompt, cache the preamble
        up to the '## Here is the input:' marker and leave the batch payload
        uncached. Otherwise, send it all as a single uncached block."""
        if self.enable_prompt_cache and _BABELDOC_INPUT_MARKER in raw_prompt:
            idx = raw_prompt.index(_BABELDOC_INPUT_MARKER)
            prefix = raw_prompt[:idx]
            suffix = raw_prompt[idx:]
            if prefix.strip():
                return [
                    {"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": suffix},
                ]
        return [{"type": "text", "text": raw_prompt}]

    # ---- counters ----
    def _update_token_count(self, usage) -> None:
        if usage is None:
            return
        in_tok = getattr(usage, "input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        # Anthropic reports input_tokens as the non-cached portion; the full
        # billed input is input_tokens + cache_read + cache_write. We track the
        # three shards separately so the UI can compute effective cost.
        self.prompt_token_count.inc(in_tok)
        self.completion_token_count.inc(out_tok)
        self.token_count.inc(in_tok + cache_read + cache_write + out_tok)
        if cache_read:
            self.cache_hit_prompt_token_count.inc(cache_read)
        if cache_write:
            self.cache_creation_prompt_token_count.inc(cache_write)

    # ---- api call ----
    def _call_api(self, user_blocks: list[dict]) -> str:
        kwargs: dict = {
            "model": self.model,
            "max_tokens": self.max_output_tokens,
            "system": self._system_content_blocks(),
            "messages": [{"role": "user", "content": user_blocks}],
        }
        if self.thinking_enabled:
            kwargs["thinking"] = {
                "type": "enabled",
                "budget_tokens": self.thinking_budget_tokens,
            }
        response = self.client.messages.create(**kwargs)
        self._update_token_count(response.usage)
        parts = [b.text for b in response.content if b.type == "text"]
        return "\n".join(parts).strip()

    # ---- BaseTranslator hook points ----
    @retry(
        retry=retry_if_exception_type(
            (anthropic.RateLimitError, anthropic.APIConnectionError)
        ),
        stop=stop_after_attempt(100),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
    def do_translate(self, text: str, rate_limit_params: dict | None = None) -> str:
        """Line/segment translation: wrap raw text with a simple directive."""
        instruction = (
            f"Translate the following input into {self.lang_out}. "
            "Output translation ONLY. If translation is unnecessary "
            "(e.g. proper nouns, codes, placeholders), return the input unchanged.\n\n"
            f"Input:\n\n{text}"
        )
        return self._call_api(user_blocks=[{"type": "text", "text": instruction}])

    @retry(
        retry=retry_if_exception_type(
            (anthropic.RateLimitError, anthropic.APIConnectionError)
        ),
        stop=stop_after_attempt(100),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
    def do_llm_translate(
        self, text: str | None, rate_limit_params: dict | None = None
    ) -> str | None:
        """LLM-only pipeline path: `text` is BabelDOC's fully-formed prompt.
        Pass it through so the `## Structure Rules` etc. reach the model verbatim,
        and cache the preamble for reuse across batches of the same document."""
        if text is None:
            return None
        return self._call_api(user_blocks=self._user_blocks_with_split_cache(text))


def build_anthropic_translator(config: ProviderConfig) -> AnthropicTranslator:
    extras = config.extra or {}
    return AnthropicTranslator(
        lang_in=config.lang_in,
        lang_out=config.lang_out,
        model=config.model,
        api_key=config.api_key,
        base_url=config.base_url,
        ignore_cache=config.ignore_cache,
        thinking_enabled=bool(extras.get("thinking_enabled", False)),
        thinking_budget_tokens=int(extras.get("thinking_budget_tokens", 2000)),
        enable_prompt_cache=bool(extras.get("enable_prompt_cache", True)),
    )
