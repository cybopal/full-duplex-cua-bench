"""Browser-tool result text, the interface profile and the executor, on invented pages."""
import asyncio
import json

import pytest

from duplexcua.envs.web import snapshot as S
from duplexcua.envs.web.interface import DEFAULT_PROFILE, PROFILES, REF_DOC, Interface
from duplexcua.envs.web.snapshot import clicked_locator
from duplexcua.envs.web.tools import MODAL_STATE, BrowserTools, CallResult, call_tool, observation_fields, page_state
from tests.runtime.envs.web_tools_fakes import (SELECTOR_DOC, START_URL, FakeBrowser, FakeServer, page_text,
                                                     snapshot_text)


def test_parse_arguments():
    assert S.parse_arguments("") == {} and S.parse_arguments('{"a": 1}') == {"a": 1}
    assert S.parse_arguments({"a": 1}) == {"a": 1}
    for bad in ("[1]", '"x"', "{", None, 3):
        with pytest.raises(ValueError):
            S.parse_arguments(bad)


def test_cap_result_cuts_only_the_part_before_the_snapshot():
    text = "x" * 5000 + "### Snapshot\n" + "y" * 9000
    capped = S.cap_result(text)
    assert capped.startswith("x" * S.RESULT_CHARS + "\n... [result truncated at 4000 chars]\n### Snapshot\n")
    assert capped.endswith("y" * 9000)
    assert S.cap_result("short ### Snapshot\nbody") == "short ### Snapshot\nbody"


def test_inline_snapshot_expands_the_link(tmp_path):
    (tmp_path / "page.yml").write_text("- button [ref=e1]\n")
    text = "### Snapshot\n- [Snapshot](page.yml)\n"
    assert S.inline_snapshot(text, tmp_path, True, 100) == "### Snapshot\n- button [ref=e1]\n\n"
    assert S.inline_snapshot(text, tmp_path, False, 100) == "### Snapshot\n(snapshot not shown for this call)\n"
    assert "(snapshot unavailable)" in S.inline_snapshot("### Snapshot\n[Snapshot](gone.yml)", tmp_path, True, 100)


def test_inline_snapshot_truncates_once():
    body = "\n" + "ab" * 30
    cut = S.inline_snapshot("head\n### Snapshot" + body, ".", True, 20)
    assert cut == "head\n### Snapshot" + body[:20] + "\n[snapshot truncated: showing first 20 of 61 chars]"
    assert S.inline_snapshot(cut, ".", True, 20) == cut
    assert observation_fields(cut) == {"truncated": True, "full_chars": 61}
    assert observation_fields("### Snapshot\nshort") == {}
    assert observation_fields(json.dumps(cut)) == {"truncated": True, "full_chars": 61}


def test_page_state():
    assert page_state("### Result\nok") is None
    text = "### Ran Playwright code\nfill('Page')\n" + snapshot_text()
    assert page_state(text) == snapshot_text()
    late_page = "typed\n### Snapshot\n- text\n### Page\n- Page URL: x"
    assert page_state(late_page) == "### Snapshot\n- text\n### Page\n- Page URL: x"


def test_profile_and_tool_filter():
    profile = PROFILES[DEFAULT_PROFILE]
    assert (profile.snapshot_chars, len(profile.tools)) == (40000, 14)
    assert profile.harness_fixes and profile.ref_only and profile.click_fallback
    from duplexcua.api import ToolSpec
    listed = [ToolSpec(name, SELECTOR_DOC + ".", {"properties": {"target": {"description": SELECTOR_DOC}},
                                                  "anyOf": [{"description": SELECTOR_DOC}]})
              for name in ("browser_tabs", "browser_evaluate", "browser_click")]
    kept = Interface().filter_tools(listed)
    assert [spec.name for spec in kept] == ["browser_click", "browser_tabs"]
    assert kept[0].description == REF_DOC + "."
    assert kept[0].parameters == {"properties": {"target": {"description": REF_DOC}},
                                  "anyOf": [{"description": REF_DOC}]}
    assert listed[2].parameters["properties"]["target"]["description"] == SELECTOR_DOC


def test_check_targets():
    iface = Interface()
    assert iface.check_targets({"target": "e12", "fields": [{"target": " f2e9 "}], "text": "#x"}) is None
    assert "Invalid target 'button.save'" in iface.check_targets({"target": "button.save"})
    assert "Invalid endTarget 7" in iface.check_targets({"startTarget": "e1", "endTarget": 7})
    assert "Invalid target 'e1x'" in iface.check_targets({"fields": [{"target": "e1x"}]})


def test_loading_uses_markers_or_the_application_rule():
    spinner = snapshot_text('- text "Loading…"')
    assert Interface(markers=("Loading…",)).loading(spinner)
    assert not Interface(markers=()).loading(spinner)
    assert not Interface(markers=("Loading…",)).loading("Loading… but no snapshot")

    class App:
        @staticmethod
        def is_loading(snapshot):
            return "rows: 0" in snapshot
    assert Interface(app=App, markers=("Loading…",)).loading(snapshot_text("rows: 0"))
    assert not Interface(app=App, markers=("Loading…",)).loading(spinner)


def run(server, call, browser=None, **options):
    browser = browser or FakeBrowser()
    notes, locators = [], []
    browser.locators = locators

    async def finished(name, error, modal, locator):
        notes.append(("finished", name, error, modal, browser.gate.locked()))
        locators.append(locator)
        return False

    async def go(tmp):
        tools = BrowserTools(**options)
        async with tools.attached(server, browser, tmp):
            result = await tools.run_call(*call, lambda name, args: notes.append(("started", name, args)), finished)
            return tools, result

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tools, result = asyncio.run(go(tmp))
    return tools, result, notes


def test_session_start_and_one_call():
    server = FakeServer(["### Ran Playwright code\nclick\n" + snapshot_text('- button "Save" [ref=e7]')])
    tools, result, notes = run(server, ("browser_click", '{"target": "e7"}'))
    assert tools.start_url == START_URL and tools.start_text == snapshot_text()
    assert [spec.name for spec in tools.specs] == ["browser_click", "browser_type", "browser_press_key",
                                                  "browser_navigate", "browser_find", "browser_snapshot",
                                                  "browser_drag", "browser_tabs"]
    assert "$schema" in tools.specs[0].parameters and REF_DOC in tools.specs[0].description
    assert SELECTOR_DOC not in json.dumps([spec.parameters for spec in tools.specs])
    assert tools.click_fallback is True and "browser_click" in tools.STATE_CHANGING
    assert result == CallResult("### Ran Playwright code\nclick\n" + snapshot_text('- button "Save" [ref=e7]'),
                                rejected=False, arguments={"target": "e7"})
    assert notes == [("started", "browser_click", {"target": "e7"}),
                     ("finished", "browser_click", None, False, True)]
    assert server.calls == [("browser_navigate", {"url": START_URL}), ("browser_click", {"target": "e7"})]


def test_rejected_calls_do_not_reach_the_browser():
    for call, error in ((("browser_evaluate", "{}"), "### Error\nunknown tool browser_evaluate"),
                        (("browser_click", "nope"), "### Error\ninvalid JSON arguments: ")):
        server = FakeServer()
        _, result, notes = run(server, call)
        assert result.rejected and result.text.startswith(error) and result.arguments == call[1]
        assert page_state(result.text) == snapshot_text()
        assert notes == [] and [name for name, _ in server.calls] == ["browser_navigate", "browser_snapshot"]


def test_modal_state_is_reported_to_finished():
    server = FakeServer([f"done\n{MODAL_STATE}\n- [\"alert\" dialog]\n"], default_snapshot=("blocked", True))
    _, result, notes = run(server, ("browser_click", '{"target": "e7"}'))
    assert notes[-1] == ("finished", "browser_click", None, True, True)
    assert result.text.endswith("### Error\nblocked")


def test_the_element_the_server_clicked_is_reported():
    code = "### Ran Playwright code\n```js\nawait page.getByRole('button', { name: 'Save' }).click();\n```\n"
    for answer, call, locator in (
            (code + snapshot_text(), "browser_click", "getByRole('button', { name: 'Save' })"),
            (code + "### Error\nTimeout", "browser_click", None),  # a failed click acted on nothing
            (code + snapshot_text(), "browser_press_key", None),
            ("### Result\nok\n" + code + snapshot_text(), "browser_click", None)):
        browser = FakeBrowser()
        run(FakeServer([answer]), (call, '{"target": "e7"}'), browser)
        assert browser.locators == [locator]
    page = "### Page\n- Page URL: http://notes.test/\nawait page.getByText('x').click();\n"
    assert clicked_locator("### Ran Playwright code\n" + page) is None  # only the code counts, not the page


def test_failed_start_navigation_raises():
    with pytest.raises(RuntimeError, match="navigate to http://notes.test/pages failed"):
        run(FakeServer(start=("net::ERR_CONNECTION_REFUSED", True)), ("browser_snapshot", ""))


def test_unknown_profile():
    with pytest.raises(ValueError):
        BrowserTools("selectors")


def test_call_tool_maps_protocol_errors():
    from mcp import MCPError
    from mcp.types import CONNECTION_CLOSED

    class Session:
        def __init__(self, error):
            self.error = error

        async def call_tool(self, name, args, read_timeout_seconds=None):
            raise self.error

    assert asyncio.run(call_tool(Session(MCPError(-32001, "Request timed out")), 1.0, "browser_click", {})) \
        == ("### Error\nRequest timed out", True)
    with pytest.raises(MCPError):
        asyncio.run(call_tool(Session(MCPError(CONNECTION_CLOSED, "Connection closed")), 1.0, "browser_click", {}))


def test_session_starts_the_server_in_the_work_directory(tmp_path, monkeypatch):
    from tests.runtime.envs.web_tools_fakes import patched_server
    server = FakeServer()

    async def go():
        tools = BrowserTools(cdp_port=9333, server_args=("--config", "x.json"))
        async with tools.session(FakeBrowser(), tmp_path / "mcp"):
            return tools.start_text

    with patched_server(monkeypatch, server):
        assert asyncio.run(go()) == page_text() + snapshot_text()[len(page_text()):]
    work = str(tmp_path / "mcp")
    assert (server.params.command, server.params.cwd) == ("playwright-mcp", work)
    assert server.params.args == ["--cdp-endpoint", "http://127.0.0.1:9333", "--output-dir", work,
                                  "--config", "x.json"]
    assert (tmp_path / "mcp" / "playwright-mcp.log").is_file()
