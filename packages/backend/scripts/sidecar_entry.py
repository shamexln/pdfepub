"""Entry point for the packaged pdfepub-sidecar.exe.

Running this script is equivalent to `python -m pdfepub_backend rpc` — starts
the JSON-RPC stdio server. When built with PyInstaller (--onedir) the
resulting executable is what Tauri spawns as its external binary in production
builds, so the end user never needs a Python interpreter on their machine.
"""
from __future__ import annotations

import os
import sys


class _InlineProcess:
    """Drop-in replacement for multiprocessing.Process that runs the target
    synchronously in the current process.

    BabelDOC spawns mp.Process for font subsetting and PDF save. Under a
    PyInstaller-frozen sidecar, Windows `spawn` re-launches our exe which
    becomes another JSON-RPC server waiting on stdin — BabelDOC times out
    (60-120 s per stage, ~6 min lost per document). Since those subprocess
    workers do only PyMuPDF calls, running them in-process is safe and
    actually faster than the timeout-then-fallback path BabelDOC uses when
    mp.Process fails.
    """

    def __init__(self, target=None, args=(), kwargs=None, **_ignored):
        self._target = target
        self._args = args or ()
        self._kwargs = kwargs or {}
        self._exitcode = None

    def start(self):
        import logging as _logging
        log = _logging.getLogger("pdfepub_backend.sidecar")
        try:
            self._target(*self._args, **self._kwargs)
            self._exitcode = 0
        except SystemExit as e:
            self._exitcode = e.code if isinstance(e.code, int) else 1
        except Exception as e:
            log.exception("inlined Process target raised: %s", e)
            self._exitcode = 1

    def is_alive(self):
        return self._exitcode is None

    def join(self, timeout=None):
        return

    def terminate(self):
        return

    def kill(self):
        return

    @property
    def exitcode(self):
        return self._exitcode


def _patch_babeldoc_multiprocessing() -> None:
    """Replace multiprocessing.Process in BabelDOC modules that assume spawn
    works. No-op outside frozen mode."""
    try:
        from babeldoc.format.pdf.document_il.backend import pdf_creater as _pc
        _pc.Process = _InlineProcess
    except Exception as e:  # best effort
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "failed to patch BabelDOC multiprocessing: %s", e
        )


def _configure_runtime() -> None:
    if getattr(sys, "frozen", False):
        bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        os.environ.setdefault("PDFEPUB_BUNDLE_DIR", bundle_dir)
        _patch_babeldoc_multiprocessing()


def main() -> int:
    # Belt-and-braces: PyInstaller's runtime hook already calls this, but
    # calling again is a no-op in the parent and correctly handles any
    # spawn-child that manages to reach here despite our mp.Process patch.
    import multiprocessing
    multiprocessing.freeze_support()

    _configure_runtime()
    # Force the `rpc` subcommand — this executable has exactly one job.
    from pdfepub_backend.cli import main as cli_main

    return cli_main(["rpc"])


if __name__ == "__main__":
    sys.exit(main())
