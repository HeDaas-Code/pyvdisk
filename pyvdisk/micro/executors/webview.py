"""WebView executor: run web-centric programs in a headless browser engine.

The page is served from a temporary local origin backed by the Guest VFS
(``/programs/<id>`` or inline files). The renderer is an external browser
binary: no third-party Python dependency is needed, and a missing browser is a
clear ``MS_ENOSYS`` rather than a silent failure.
"""
from __future__ import annotations

import functools
import http.server
import os
import posixpath
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ..errors import ErrorCode, MSError
from ..manifest import ProgramManifest
from ..protocol import ExecutionRequest, ExecutionResult
from ..registry import ExecutorDescriptor, ExecutorKind

BROWSER_ENV = "PYVDISK_WEBVIEW_BROWSER"
_BROWSER_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
    "microsoft-edge",
    "microsoft-edge-stable",
)


def find_browser():
    """Return a browser executable path, or None when none is installed."""
    explicit = os.environ.get(BROWSER_ENV)
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return str(candidate)
        return shutil.which(explicit)
    for name in _BROWSER_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


class WebViewExecutor:
    def __init__(self, browser=None, data_disk=None):
        self.browser = browser
        self.data_disk = data_disk

    def descriptor(self, executor_id="exec-webview"):
        # type: (str) -> ExecutorDescriptor
        return ExecutorDescriptor(
            executor_id=executor_id,
            kind=ExecutorKind.WEB,
            formats=("web",),
            architectures=("host",),
            abi_versions=("ms-abi-1",),
            provided_caps=("cpu.compute", "fs.vdisk", "web.render"),
            version="0.1",
        )

    def _stage(self, manifest, request, site):
        # type: (ProgramManifest, ExecutionRequest, Path) -> str
        files = dict(request.parameters.get("files") or {})
        for name, content in files.items():
            relative = str(name).replace("\\", "/").lstrip("/")
            if not relative or ".." in relative.split("/"):
                raise MSError(ErrorCode.MS_EINVAL, "invalid web asset path", detail={"path": name})
            target = site / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(str(content), encoding="utf-8")
        if request.source:
            (site / "index.html").write_text(str(request.source), encoding="utf-8")
            return "/index.html"
        if self.data_disk is not None:
            entry = str(manifest.entry or "")
            if not entry.startswith("/"):
                raise MSError(ErrorCode.MS_EINVAL, "web entry must be absolute", detail={"entry": entry})
            base = posixpath.dirname(entry)
            relative_entry = posixpath.basename(entry)
            for top, dirs, names in self.data_disk.fs.walk(base):
                for name in names:
                    source_path = posixpath.join(top, name)
                    relative = posixpath.relpath(source_path, base)
                    if ".." in relative.split("/"):
                        continue
                    target = site / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(self.data_disk.fs.read_file(source_path))
            if not (site / relative_entry).is_file():
                raise MSError(ErrorCode.MS_ENOENT, "web entry does not exist", detail={"entry": entry})
            return "/" + relative_entry
        if files:
            return "/index.html"
        raise MSError(ErrorCode.MS_EINVAL, "web program has no source or data disk")

    def _run_browser(self, browser, url, profile, wall_ms):
        command = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--user-data-dir=" + profile,
            "--virtual-time-budget=2000",
            "--dump-dom",
            url,
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=(os.name == "posix"),
        )
        try:
            stdout, stderr = process.communicate(timeout=max(0.05, wall_ms / 1000.0))
            return process.returncode, stdout or "", stderr or "", False
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            stdout, stderr = process.communicate()
            return 124, stdout or "", stderr or "", True

    def submit(self, manifest, request):
        # type: (ProgramManifest, ExecutionRequest) -> ExecutionResult
        started = time.monotonic()
        browser = self.browser or find_browser()
        if not browser:
            raise MSError(
                ErrorCode.MS_ENOSYS,
                "no webview browser found; set PYVDISK_WEBVIEW_BROWSER",
            )
        with tempfile.TemporaryDirectory(prefix="pyvdisk-webview-") as root:
            site = Path(root) / "site"
            site.mkdir()
            profile = str(Path(root) / "profile")
            entry_url = self._stage(manifest, request, site)
            handler = functools.partial(_QuietHandler, directory=str(site))
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = "http://127.0.0.1:%d%s" % (server.server_address[1], entry_url)
                code, stdout, stderr, timed_out = self._run_browser(
                    browser, url, profile, int(request.limits.wall_ms)
                )
            finally:
                server.shutdown()
                server.server_close()
            duration = int((time.monotonic() - started) * 1000)
            if timed_out:
                return ExecutionResult(
                    run_id=request.run_id,
                    operation_id=request.operation_id,
                    status="timed_out",
                    exit_code=124,
                    stdout=stdout,
                    stderr=stderr,
                    error="webview exceeded wall time",
                    duration_ms=duration,
                )
            status = "succeeded" if code == 0 else "failed"
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status=status,
                exit_code=int(code),
                stdout=stdout,
                stderr=stderr,
                error="" if status == "succeeded" else "browser exited with %d" % code,
                duration_ms=duration,
            )
