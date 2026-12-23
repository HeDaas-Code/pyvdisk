"""WebView executor: DOM rendering, assets, timeout and missing browser."""
from __future__ import annotations

import os

import pytest

from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.executors.webview import BROWSER_ENV, WebViewExecutor, find_browser
from pyvdisk.micro.manifest import ProgramManifest
from pyvdisk.micro.protocol import ExecutionLimits, ExecutionRequest
from pyvdisk.micro.service import MicroExecutionService


def _browser():
    browser = os.environ.get(BROWSER_ENV) or find_browser()
    if not browser:
        pytest.skip("no browser available for WebView tests")
    return browser


def _manifest():
    return ProgramManifest(
        program_id="web-demo",
        format="web",
        architecture="host",
        abi="ms-abi-1",
        entry="<request>",
        runtime="webview",
        runtime_version="0.1",
    )


def _request(source, **overrides):
    values = dict(program_id="web-demo", format="web", source=source)
    values.update(overrides)
    return ExecutionRequest(**values)


def test_inline_dom_and_javascript():
    html = (
        "<!doctype html><div id='out'>start</div>"
        "<script>document.getElementById('out').textContent='webview-ok';</script>"
    )
    result = WebViewExecutor(browser=_browser()).submit(_manifest(), _request(html))
    assert result.status == "succeeded"
    assert result.exit_code == 0
    assert "webview-ok" in result.stdout


def test_assets_are_served_and_fetched():
    html = (
        "<!doctype html><div id='out'>pending</div>"
        "<script>fetch('data.json').then(r => r.json()).then(d => {"
        "document.getElementById('out').textContent = d.value;"
        "}).catch(e => { document.getElementById('out').textContent = 'err:' + e; });</script>"
    )
    request = _request(html, parameters={"files": {"data.json": '{"value":"asset-ok"}'}})
    result = WebViewExecutor(browser=_browser()).submit(_manifest(), request)
    assert result.status == "succeeded"
    assert "asset-ok" in result.stdout


def test_infinite_script_times_out():
    html = "<!doctype html><div id='out'>x</div><script>while (true) {}</script>"
    result = WebViewExecutor(browser=_browser()).submit(
        _manifest(),
        _request(html, limits=ExecutionLimits(wall_ms=400)),
    )
    assert result.status == "timed_out"
    assert result.exit_code == 124


def test_missing_browser_is_enosys(monkeypatch):
    monkeypatch.setattr("pyvdisk.micro.executors.webview.find_browser", lambda: None)
    with pytest.raises(MSError) as info:
        WebViewExecutor(browser=None).submit(_manifest(), _request("<h1>x</h1>"))
    assert info.value.code is ErrorCode.MS_ENOSYS


def test_service_dispatches_web_format():
    html = "<!doctype html><div id='out'>from-service</div>"
    service = MicroExecutionService(executor=WebViewExecutor(browser=_browser()))
    result = service.submit(_request(html))
    assert result.status == "succeeded"
    assert "from-service" in result.stdout
