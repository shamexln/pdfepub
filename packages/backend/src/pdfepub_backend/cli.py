from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from pdfepub_backend import __version__
from pdfepub_backend.providers import ProviderConfig, build_translator
from pdfepub_backend.storage import init_db
from pdfepub_backend.translate import TranslateOptions, run as run_translate

logger = logging.getLogger("pdfepub_backend.cli")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdfepub-backend",
        description="Bilingual PDF translation backend (wraps BabelDOC).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    tr = sub.add_parser("translate", help="Translate a PDF")
    tr.add_argument("input", type=Path, help="Input PDF path")
    tr.add_argument("output_dir", type=Path, help="Output directory")
    tr.add_argument(
        "--provider",
        required=True,
        choices=["openai", "anthropic"],
        help="LLM provider",
    )
    tr.add_argument("--model", required=True, help="Model / deployment name")
    tr.add_argument("--base-url", default=None, help="Provider base URL (optional)")
    tr.add_argument(
        "--api-key-env",
        default=None,
        help="Environment variable name holding the API key. "
        "Defaults: GAIA_PAT for openai (Draeger Gaia), ANTHROPIC_API_KEY for anthropic.",
    )
    tr.add_argument("--lang-in", default="en")
    tr.add_argument("--lang-out", default="zh")
    tr.add_argument("--pages", default=None, help="Page ranges like '1-3,5,7-'")
    tr.add_argument("--qps", type=int, default=2)
    tr.add_argument(
        "--reasoning-effort",
        default="medium",
        choices=["none", "low", "medium", "high"],
        help="For reasoning-capable OpenAI models (o1/o3/gpt-5*). Ignored otherwise. 'none' disables.",
    )
    tr.add_argument(
        "--thinking",
        action="store_true",
        help="Enable Anthropic extended thinking (claude-4 models).",
    )
    tr.add_argument(
        "--thinking-budget-tokens",
        type=int,
        default=2000,
        help="Budget for Anthropic extended thinking when --thinking is set.",
    )
    tr.add_argument("--glossary", action="append", default=[], help="Glossary CSV path (repeatable)")
    tr.add_argument("--auto-extract-glossary", action="store_true")
    tr.add_argument("--ignore-cache", action="store_true")
    tr.add_argument("--keep-watermark", action="store_true", help="Keep BabelDOC watermark")
    tr.add_argument("--no-dual", action="store_true")
    tr.add_argument("--no-mono", action="store_true")
    tr.add_argument("--debug", action="store_true")

    sub.add_parser("init-db", help="Initialize the local SQLite store")
    sub.add_parser("list-providers", help="List registered providers")
    sub.add_parser("rpc", help="Run the JSON-RPC sidecar over stdio (used by the Tauri UI)")

    return parser


def _resolve_api_key(provider: str, env_name: str | None) -> str:
    if env_name is None:
        env_name = "GAIA_PAT" if provider == "openai" else "ANTHROPIC_API_KEY"
    value = os.environ.get(env_name)
    if not value:
        raise SystemExit(
            f"ERROR: environment variable {env_name!r} is not set. "
            f"Pass --api-key-env to point at a different variable."
        )
    return value


def _build_provider_config(args: argparse.Namespace) -> ProviderConfig:
    api_key = _resolve_api_key(args.provider, args.api_key_env)
    reasoning = None if args.reasoning_effort == "none" else args.reasoning_effort
    return ProviderConfig(
        provider_key=args.provider,
        model=args.model,
        base_url=args.base_url,
        api_key=api_key,
        lang_in=args.lang_in,
        lang_out=args.lang_out,
        reasoning_effort=reasoning,
        ignore_cache=args.ignore_cache,
        extra={
            "thinking_enabled": args.thinking,
            "thinking_budget_tokens": args.thinking_budget_tokens,
        },
    )


def _cmd_translate(args: argparse.Namespace) -> int:
    if not args.input.exists():
        logger.error("Input file does not exist: %s", args.input)
        return 2
    provider_cfg = _build_provider_config(args)
    translator = build_translator(provider_cfg)

    options = TranslateOptions(
        input_file=args.input,
        lang_in=args.lang_in,
        lang_out=args.lang_out,
        pages=args.pages,
        output_dir=args.output_dir,
        qps=args.qps,
        no_watermark=not args.keep_watermark,
        no_dual=args.no_dual,
        no_mono=args.no_mono,
        auto_extract_glossary=args.auto_extract_glossary,
        glossary_files=[Path(p) for p in args.glossary],
        ignore_cache=args.ignore_cache,
        debug=args.debug,
    )

    def on_event(event: dict) -> None:
        etype = event.get("type")
        if etype == "progress_update":
            stage = event.get("stage", "?")
            progress = event.get("overall_progress", 0)
            logger.info("[%s] %.1f%%", stage, progress)

    result = run_translate(translator, options, progress_cb=on_event)
    logger.info("---- Translation complete ----")
    logger.info("Mono PDF:  %s", result.mono_pdf)
    logger.info("Dual PDF:  %s", result.dual_pdf)
    logger.info("Elapsed:   %.1fs", result.seconds)
    logger.info(
        "Tokens: total=%d prompt=%d completion=%d cache_read=%d cache_write=%d",
        result.total_tokens,
        result.prompt_tokens,
        result.completion_tokens,
        result.cache_hit_prompt_tokens,
        result.cache_creation_prompt_tokens,
    )
    return 0


def _cmd_init_db(_: argparse.Namespace) -> int:
    path = init_db()
    logger.info("Initialized SQLite DB at: %s", path)
    return 0


def _cmd_list_providers(_: argparse.Namespace) -> int:
    from pdfepub_backend.providers.base import registry, _ensure_builtins_registered

    _ensure_builtins_registered()
    for key in registry.keys():
        print(key)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "translate":
            return _cmd_translate(args)
        if args.command == "init-db":
            return _cmd_init_db(args)
        if args.command == "list-providers":
            return _cmd_list_providers(args)
        if args.command == "rpc":
            from pdfepub_backend.rpc import serve_stdio

            return serve_stdio()
    except SystemExit:
        raise
    except Exception:
        logger.exception("command failed")
        return 1
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
