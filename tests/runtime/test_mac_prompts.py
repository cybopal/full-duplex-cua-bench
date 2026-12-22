"""The English suite preserves fixed model-facing text and per-protocol tool descriptions."""
from duplexcua.agents.prompts import load_prompts
from duplexcua.agents.realtime import gpt_live
from duplexcua.api import SessionConfig, ToolSpec
from duplexcua.envs.macos.profile import MACOS_PROFILE


def test_delegated_instructions_and_tool_descriptions(monkeypatch):
    monkeypatch.setenv(gpt_live.KEY_ENV, "test")
    prompts = load_prompts(MACOS_PROFILE.prompts, "en")
    tools = (ToolSpec("say", "original", {}),)
    assert prompts.tools_for("gemini_live", tools) == tools
    assert prompts.tools_for("qwen_realtime", tools)[0].description != "original"
    assert prompts.system_instructions("ignored") == prompts.instructions[0][1]
    session = gpt_live.DelegatingRealtimeSession({"model": "gpt-live-1.1", "planner": "gpt-6-luna"})
    options = prompts.protocol_options[session.info.protocol]
    payload = session.session_payload(SessionConfig(prompts.system_instructions(""),
                                      prompts.tools_for(session.info.protocol, tools), None, options=options))
    front, planner = options["delegation_instructions"]
    assert payload["instructions"] == front
    assert payload["delegation"]["responses"]["instructions"] == planner
    assert tools[0].description == "original"
