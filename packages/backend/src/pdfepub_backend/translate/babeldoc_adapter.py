from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from babeldoc.docvision.doclayout import DocLayoutModel
from babeldoc.format.pdf.high_level import async_translate, init as _babeldoc_init
from babeldoc.format.pdf.translation_config import (
    TranslationConfig,
    WatermarkOutputMode,
)
from babeldoc.glossary import Glossary
from babeldoc.translator.translator import (
    BaseTranslator,
    set_translate_rate_limiter,
)

logger = logging.getLogger(__name__)


class CancelledTranslation(RuntimeError):
    """Raised when a translation is aborted via TranslateOptions.cancel_event."""


_INITIALIZED = False


def _ensure_babeldoc_initialized() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    _babeldoc_init()
    _INITIALIZED = True


@dataclass
class TranslateOptions:
    input_file: Path
    lang_in: str = "en"
    lang_out: str = "zh"
    pages: str | None = None
    output_dir: Path | None = None
    qps: int = 2
    no_watermark: bool = True
    no_dual: bool = False
    no_mono: bool = False
    auto_extract_glossary: bool = False
    glossary_files: list[Path] = field(default_factory=list)
    ignore_cache: bool = False
    debug: bool = False
    # When set, the adapter aborts the pipeline at the next progress tick.
    # BabelDOC's internal CancelledError plumbing closes the executor thread,
    # but ONNX / API calls already in-flight are allowed to finish.
    cancel_event: threading.Event | None = None


@dataclass
class TranslateResult:
    mono_pdf: Path | None
    dual_pdf: Path | None
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    cache_hit_prompt_tokens: int
    cache_creation_prompt_tokens: int
    seconds: float
    provider: str
    model: str


ProgressCallback = Callable[[dict[str, Any]], None]


def _watermark_mode(no_watermark: bool) -> WatermarkOutputMode:
    return (
        WatermarkOutputMode.NoWatermark if no_watermark else WatermarkOutputMode.Watermarked
    )


def _load_glossaries(paths: list[Path], lang_out: str) -> list[Glossary]:
    out: list[Glossary] = []
    for p in paths:
        if not p.exists() or not p.is_file():
            logger.warning(f"Glossary file not found or not a file: {p}")
            continue
        try:
            g = Glossary.from_csv(p, lang_out)
            if g.entries:
                out.append(g)
                logger.info(f"Loaded glossary '{g.name}' with {len(g.entries)} entries")
        except Exception as e:
            logger.error(f"Failed to load glossary {p}: {e}")
    return out


async def translate_pdf(
    translator: BaseTranslator,
    options: TranslateOptions,
    progress_cb: ProgressCallback | None = None,
) -> TranslateResult:
    _ensure_babeldoc_initialized()
    set_translate_rate_limiter(options.qps)

    doc_layout_model = DocLayoutModel.load_onnx()
    glossaries = _load_glossaries(options.glossary_files, options.lang_out)

    if options.output_dir:
        options.output_dir.mkdir(parents=True, exist_ok=True)

    config = TranslationConfig(
        translator=translator,
        input_file=str(options.input_file),
        lang_in=options.lang_in,
        lang_out=options.lang_out,
        doc_layout_model=doc_layout_model,
        pages=options.pages,
        output_dir=str(options.output_dir) if options.output_dir else None,
        qps=options.qps,
        no_dual=options.no_dual,
        no_mono=options.no_mono,
        watermark_output_mode=_watermark_mode(options.no_watermark),
        glossaries=glossaries,
        auto_extract_glossary=options.auto_extract_glossary,
        debug=options.debug,
    )

    import time

    start = time.monotonic()
    result_holder: dict[str, Any] = {"result": None}
    cancelled = False

    async def _consume() -> None:
        """Drive BabelDOC's async generator to completion (or cancellation)."""
        gen = async_translate(config)
        try:
            async for event in gen:
                if progress_cb is not None:
                    try:
                        progress_cb(event)
                    except Exception:
                        logger.exception("progress callback raised")
                etype = event.get("type")
                if etype == "finish":
                    result_holder["result"] = event.get("translate_result")
                    break
                if etype == "error":
                    raise RuntimeError(
                        f"BabelDOC translation failed: {event.get('error')}"
                    )
        finally:
            # Safe here: consumer task is exiting, no concurrent iteration.
            try:
                await gen.aclose()
            except Exception:
                pass

    consume_task = asyncio.create_task(_consume())

    # Watchdog: poll the external cancel flag every 200 ms. When triggered,
    # cancel the consume_task — that injects CancelledError at the next
    # `await` point inside BabelDOC's async_translate, which catches it and
    # signals its internal executor via cancel_event. We avoid touching the
    # generator directly (which would raise "generator already running"
    # because the consumer task is iterating it concurrently).
    async def _watch_cancel() -> None:
        assert options.cancel_event is not None
        while not consume_task.done():
            if options.cancel_event.is_set():
                consume_task.cancel()
                return
            try:
                await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                return

    watch_task: asyncio.Task | None = None
    if options.cancel_event is not None:
        watch_task = asyncio.create_task(_watch_cancel())

    try:
        await consume_task
    except asyncio.CancelledError:
        cancelled = True
    finally:
        if watch_task is not None:
            watch_task.cancel()
            try:
                await watch_task
            except (asyncio.CancelledError, Exception):
                pass

    elapsed = time.monotonic() - start
    result_obj = result_holder["result"]

    if cancelled or (options.cancel_event is not None and options.cancel_event.is_set()):
        raise CancelledTranslation(f"translation cancelled after {elapsed:.1f}s")

    mono = getattr(result_obj, "mono_pdf_path", None) if result_obj else None
    dual = getattr(result_obj, "dual_pdf_path", None) if result_obj else None

    def _counter(attr: str) -> int:
        counter = getattr(translator, attr, None)
        return int(counter.value) if counter is not None else 0

    return TranslateResult(
        mono_pdf=Path(mono) if mono else None,
        dual_pdf=Path(dual) if dual else None,
        total_tokens=_counter("token_count"),
        prompt_tokens=_counter("prompt_token_count"),
        completion_tokens=_counter("completion_token_count"),
        cache_hit_prompt_tokens=_counter("cache_hit_prompt_token_count"),
        cache_creation_prompt_tokens=_counter("cache_creation_prompt_token_count"),
        seconds=elapsed,
        provider=getattr(translator, "name", "unknown"),
        model=getattr(translator, "model", "unknown"),
    )


def run(
    translator: BaseTranslator,
    options: TranslateOptions,
    progress_cb: ProgressCallback | None = None,
) -> TranslateResult:
    return asyncio.run(translate_pdf(translator, options, progress_cb))
