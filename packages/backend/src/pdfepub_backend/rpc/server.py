"""Stdio JSON-RPC 2.0 server with LSP Content-Length framing.

Protocol contract: packages/shared-schema/schema/rpc-methods.json

Frame format:
    Content-Length: N\r\n
    \r\n
    <UTF-8 JSON payload of length N>

All methods are synchronous from the caller's perspective; the `translate`
method runs the (potentially long) BabelDOC pipeline on a worker thread and
emits `progress` notifications as JSON-RPC notifications while the main
thread continues reading new requests (e.g. a `cancel`).
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Callable

from pdfepub_backend import __version__
from pdfepub_backend.providers import ProviderConfig, build_translator
from pdfepub_backend.providers.base import _ensure_builtins_registered, registry
from pdfepub_backend.storage import glossary as glossary_service
from pdfepub_backend.storage.glossary import Term, term_to_dict
from pdfepub_backend.translate import TranslateOptions, run as run_translate
from pdfepub_backend.translate.babeldoc_adapter import CancelledTranslation

logger = logging.getLogger("pdfepub_backend.rpc")


_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602
_JSONRPC_INTERNAL_ERROR = -32603
_SERVER_ERROR = -32000


@dataclass
class Frame:
    payload: bytes


class FrameCodec:
    """Reads / writes LSP-style Content-Length framed messages over binary streams.

    Thread-safety: writes are serialised via a lock so progress notifications
    emitted from a worker thread don't interleave bytes with responses sent
    from the main thread.
    """

    def __init__(self, input_stream: BinaryIO, output_stream: BinaryIO) -> None:
        self._in = input_stream
        self._out = output_stream
        self._write_lock = threading.Lock()

    def read(self) -> Frame | None:
        content_length: int | None = None
        while True:
            line = self._in.readline()
            if not line:
                return None
            stripped = line.strip()
            if not stripped:
                break
            name, _, value = stripped.partition(b":")
            if name.strip().lower() == b"content-length":
                content_length = int(value.strip())
        if content_length is None:
            raise ValueError("missing Content-Length header")
        data = self._in.read(content_length)
        if len(data) != content_length:
            raise EOFError(f"expected {content_length} bytes, got {len(data)}")
        return Frame(data)

    def write(self, obj: dict) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
        with self._write_lock:
            self._out.write(header)
            self._out.write(payload)
            self._out.flush()


@dataclass
class ActiveJob:
    job_id: str
    cancel_event: threading.Event


class RpcServer:
    def __init__(self, codec: FrameCodec) -> None:
        self.codec = codec
        self._methods: dict[str, Callable[[dict], Any]] = {}
        self._jobs: dict[str, ActiveJob] = {}
        self._jobs_lock = threading.Lock()

    def register(self, name: str, handler: Callable[[dict], Any]) -> None:
        self._methods[name] = handler

    # --- outbound notifications ---
    def notify(self, method: str, params: dict) -> None:
        self.codec.write({"jsonrpc": "2.0", "method": method, "params": params})

    # --- job registry (used by translate / cancel handlers) ---
    def register_job(self, job_id: str) -> ActiveJob:
        job = ActiveJob(job_id=job_id, cancel_event=threading.Event())
        with self._jobs_lock:
            self._jobs[job_id] = job
        return job

    def finish_job(self, job_id: str) -> None:
        with self._jobs_lock:
            self._jobs.pop(job_id, None)

    def request_cancel(self, job_id: str) -> bool:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        if job is None:
            return False
        job.cancel_event.set()
        return True

    # --- main loop: read a frame, dispatch each on its own worker thread so a
    #     long-running translate can coexist with an incoming cancel request. ---
    def serve(self) -> None:
        while True:
            try:
                frame = self.codec.read()
            except Exception as e:
                logger.error("Frame read failed: %s", e)
                self._send_error(None, _JSONRPC_PARSE_ERROR, f"Parse error: {e}")
                return
            if frame is None:
                logger.info("Client closed connection")
                return
            try:
                msg = json.loads(frame.payload.decode("utf-8"))
            except json.JSONDecodeError as e:
                self._send_error(None, _JSONRPC_PARSE_ERROR, f"Invalid JSON: {e}")
                continue
            # Spawn a worker thread per request — responses come back via the
            # codec's write lock, so replies stay well-framed even under
            # concurrent dispatch.
            threading.Thread(
                target=self._dispatch, args=(msg,), daemon=True
            ).start()

    def _dispatch(self, msg: dict) -> None:
        msg_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if not method:
            self._send_error(msg_id, _JSONRPC_INVALID_REQUEST, "missing method")
            return
        handler = self._methods.get(method)
        if handler is None:
            self._send_error(msg_id, _JSONRPC_METHOD_NOT_FOUND, f"Unknown method: {method}")
            return
        try:
            result = handler(params)
        except ValueError as e:
            self._send_error(msg_id, _JSONRPC_INVALID_PARAMS, str(e))
            return
        except CancelledTranslation as e:
            self._send_error(msg_id, _SERVER_ERROR, f"cancelled: {e}")
            return
        except Exception as e:
            tb = traceback.format_exc()
            logger.error("method %s failed: %s\n%s", method, e, tb)
            self._send_error(msg_id, _SERVER_ERROR, f"{type(e).__name__}: {e}")
            return
        if msg_id is not None:
            self.codec.write({"jsonrpc": "2.0", "id": msg_id, "result": result})

    def _send_error(self, msg_id: Any, code: int, message: str) -> None:
        if msg_id is None:
            return
        self.codec.write(
            {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
        )


# ---- method handlers ----

def _resolve_api_key(params: dict) -> str:
    api_key = params.get("api_key")
    if api_key:
        return api_key
    env_name = params.get("api_key_env")
    if not env_name:
        env_name = (
            "GAIA_PAT" if params.get("provider") == "openai" else "ANTHROPIC_API_KEY"
        )
    value = os.environ.get(env_name)
    if not value:
        raise ValueError(f"API key not found: env var '{env_name}' is not set")
    return value


def _handle_ping(_: dict) -> dict:
    return {"pong": True, "version": __version__}


def _handle_list_providers(_: dict) -> dict:
    _ensure_builtins_registered()
    return {"providers": registry.keys()}


def _make_translate_handler(server: RpcServer) -> Callable[[dict], dict]:
    def handle(params: dict) -> dict:
        provider = params.get("provider")
        model = params.get("model")
        input_path = params.get("input_path")
        output_dir = params.get("output_dir")
        if not (provider and model and input_path and output_dir):
            raise ValueError("missing one of: provider, model, input_path, output_dir")

        api_key = _resolve_api_key(params)
        job_id = params.get("job_id") or f"job-{os.urandom(4).hex()}"
        reasoning = params.get("reasoning_effort", "medium")
        if reasoning in (None, "", "none"):
            reasoning = None

        cfg = ProviderConfig(
            provider_key=provider,
            model=model,
            base_url=params.get("base_url"),
            api_key=api_key,
            lang_in=params.get("lang_in", "en"),
            lang_out=params.get("lang_out", "zh"),
            reasoning_effort=reasoning,
            ignore_cache=bool(params.get("ignore_cache", False)),
            extra={
                "thinking_enabled": bool(params.get("thinking", False)),
            },
        )
        translator = build_translator(cfg)

        # Materialise SQLite-backed glossary + any explicitly-supplied CSV paths.
        glossary_paths: list[Path] = [Path(p) for p in params.get("glossary_files", []) or []]
        if params.get("use_db_glossary", True):
            auto = glossary_service.materialise_for_translate(cfg.lang_in, cfg.lang_out)
            if auto is not None:
                glossary_paths.append(auto)

        job = server.register_job(job_id)

        options = TranslateOptions(
            input_file=Path(input_path),
            lang_in=cfg.lang_in,
            lang_out=cfg.lang_out,
            pages=params.get("pages"),
            output_dir=Path(output_dir),
            qps=int(params.get("qps", 2)),
            no_watermark=not bool(params.get("keep_watermark", False)),
            no_dual=bool(params.get("no_dual", False)),
            no_mono=bool(params.get("no_mono", False)),
            glossary_files=glossary_paths,
            ignore_cache=cfg.ignore_cache,
            debug=bool(params.get("debug", False)),
            cancel_event=job.cancel_event,
        )

        def on_event(event: dict) -> None:
            if event.get("type", "").startswith("progress"):
                server.notify(
                    "progress",
                    {
                        "job_id": job_id,
                        "type": event.get("type"),
                        "stage": event.get("stage"),
                        "stage_progress": event.get("stage_progress"),
                        "stage_current": event.get("stage_current"),
                        "stage_total": event.get("stage_total"),
                        "overall_progress": event.get("overall_progress"),
                    },
                )

        try:
            result = run_translate(translator, options, progress_cb=on_event)
        finally:
            server.finish_job(job_id)
        return {
            "job_id": job_id,
            "mono_pdf": str(result.mono_pdf) if result.mono_pdf else None,
            "dual_pdf": str(result.dual_pdf) if result.dual_pdf else None,
            "total_tokens": result.total_tokens,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "cache_hit_prompt_tokens": result.cache_hit_prompt_tokens,
            "cache_creation_prompt_tokens": result.cache_creation_prompt_tokens,
            "seconds": result.seconds,
            "provider": result.provider,
            "model": result.model,
        }

    return handle


def _make_cancel_handler(server: RpcServer) -> Callable[[dict], dict]:
    def handle(params: dict) -> dict:
        job_id = params.get("job_id")
        if not job_id:
            raise ValueError("missing 'job_id'")
        cancelled = server.request_cancel(job_id)
        return {"cancelled": cancelled, "job_id": job_id}

    return handle


# ---- M3 glossary handlers ----

def _handle_glossary_list(params: dict) -> dict:
    items = glossary_service.list_terms(
        source_lang=params.get("source_lang"),
        target_lang=params.get("target_lang"),
        scope=params.get("scope"),
    )
    return {"terms": [term_to_dict(t) for t in items]}


def _handle_glossary_upsert(params: dict) -> dict:
    required = ("source_text", "target_text", "source_lang", "target_lang")
    for key in required:
        if not params.get(key):
            raise ValueError(f"missing '{key}'")
    term = Term(
        id=params.get("id"),
        source_text=params["source_text"],
        target_text=params["target_text"],
        source_lang=params["source_lang"],
        target_lang=params["target_lang"],
        case_sensitive=bool(params.get("case_sensitive", False)),
        scope=params.get("scope", "global"),
        notes=params.get("notes"),
    )
    saved = glossary_service.upsert_term(term)
    return {"term": term_to_dict(saved)}


def _handle_glossary_delete(params: dict) -> dict:
    term_id = params.get("id")
    if term_id is None:
        raise ValueError("missing 'id'")
    ok = glossary_service.delete_term(int(term_id))
    return {"deleted": ok}


def _handle_glossary_import_csv(params: dict) -> dict:
    path = params.get("path")
    if not path:
        raise ValueError("missing 'path'")
    count = glossary_service.import_csv(
        Path(path),
        source_lang=params.get("source_lang", "en"),
        target_lang=params.get("target_lang", "zh"),
        scope=params.get("scope", "global"),
    )
    return {"imported": count}


def serve_stdio() -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Stdout is reserved for JSON-RPC frames; everything else goes to stderr.
    codec = FrameCodec(input_stream=sys.stdin.buffer, output_stream=sys.stdout.buffer)
    server = RpcServer(codec)
    server.register("ping", _handle_ping)
    server.register("list_providers", _handle_list_providers)
    server.register("translate", _make_translate_handler(server))
    server.register("cancel", _make_cancel_handler(server))
    server.register("glossary_list", _handle_glossary_list)
    server.register("glossary_upsert", _handle_glossary_upsert)
    server.register("glossary_delete", _handle_glossary_delete)
    server.register("glossary_import_csv", _handle_glossary_import_csv)
    logger.info("pdfepub sidecar v%s ready (stdio JSON-RPC)", __version__)
    try:
        server.serve()
    except KeyboardInterrupt:
        logger.info("sidecar interrupted, exiting")
    return 0
