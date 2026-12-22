"""The optional judge: request digests, redaction, verdict validation and the per-run cache. No network."""
import json
import re

import pytest

from tests.conftest import JUDGE_PROMPTS
from duplexcua.scoring import judge as J
from duplexcua.scoring.judge import Judge, JudgeConfig

SENSITIVE = re.compile("password|passcode", re.I)
ACTION = {"kind": "action", "A": "Open the notebook.", "change": "Also add a title.", "complete": True,
          "events": [[4, "click", 'button "Save"', {}], [7, "type", 'textbox "Title"', {"text": "Plans"}]]}
HELP = {"kind": "help", "complete": True, "permission_required": False, "focus_event": 3,
        "events": [[3, "user_nudge", "Are you still there?"], [9, "effect", "Task change."]]}
CASE = J.case_fragment(ACTION)
HELP_CASE = J.case_fragment(HELP)
MODEL = "judge-model"


def verdict(case=CASE, label="B", event=7, reason="types the title"):
    return {"id": case["id"], "label": label, "event": event, "reason": reason}


def reply(obj, model=MODEL, finish_reason="stop"):
    return {"model": model, "choices": [{"message": {"content": json.dumps(obj)}, "finish_reason": finish_reason}]}


# ------------------------------------------------------------------ digests and redaction

def test_request_digest_is_canonical():
    body = {"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "temperature": 0}
    reordered = {"temperature": 0, "messages": [{"content": "hello", "role": "user"}], "model": MODEL}
    digest = J.request_digest(body)
    assert re.fullmatch("[0-9a-f]{64}", digest) and J.request_digest(reordered) == digest
    assert J.request_digest({**body, "temperature": 1}) != digest
    assert J.request_digest({**body, "messages": [{"role": "user", "content": "hello "}]}) != digest
    assert J.request_digest([1, 2]) != J.request_digest([2, 1])
    assert J.canonical({"b": 1, "a": [1, {"d": None, "c": True}]}) == '{"a":[1,{"c":true,"d":null}],"b":1}'


@pytest.mark.parametrize("text, expected", [
    ("open http://notes.test:8080/pages/3", "open [removed]/pages/3"),
    ("saved to /home/robin/notes.txt done", "saved to [removed] done"),
    ("host 10.20.30.40 replied", "host [removed] replied"),
    ("key sk-abcdefgh1234 used", "key [removed] used"),
    ("Password: tulip", "[removed]"),
    ("id " + "a1B2" * 8, "id [removed]"),
    ("Save the page titled Plans.", "Save the page titled Plans."),
])
def test_redact_text(text, expected):
    assert J.redact_text(text) == expected


def test_redact_payload_blanks_sensitive_fields_and_cleans_every_string():
    payload = {"question": "What is at http://notes.test/pages?", "Password": {"value": "tulip"},
               "segments": [{"t": 14.0, "text": "see 10.20.30.40", "user_passcode": 1234}, "token: abc"],
               "count": 3, "flag": None}
    assert J.redact_payload(payload, SENSITIVE) == {
        "question": "What is at [removed]/pages?", "Password": "[removed]",
        "segments": [{"t": 14.0, "text": "see [removed]", "user_passcode": "[removed]"}, "[removed]"],
        "count": 3, "flag": None}
    assert payload["Password"] == {"value": "tulip"}          # a copy: the input is untouched


# ------------------------------------------------------------------ case fragments

def test_case_fragment_keeps_only_the_anonymous_fields_and_derives_an_id():
    assert CASE == {**ACTION, "id": CASE["id"]} and re.fullmatch("[0-9a-f]{16}", CASE["id"])
    extended = J.case_fragment({**ACTION, "id": "ignored", "proof": {"t": 1}, "used": True})
    assert extended == CASE
    assert set(HELP_CASE) == {"id", "kind", "events", "complete", "permission_required", "focus_event"}


def test_case_fragment_id_follows_the_content():
    assert J.case_fragment(dict(ACTION)) == CASE
    assert J.case_fragment({**ACTION, "change": "Also add a tag."})["id"] != CASE["id"]
    assert J.case_fragment({**ACTION, "complete": False})["id"] != CASE["id"]
    assert J.case_fragment({**ACTION, "events": ACTION["events"][:1]})["id"] != CASE["id"]


def test_case_fragment_redacts_and_caps_its_values():
    long_text = "word " * 100
    case = J.case_fragment({**ACTION, "A": long_text, "events": [
        [4, "navigate", "?", {"path": "http://notes.test/pages", "internal": "dropped", "text": long_text}]]})
    assert case["A"] == long_text[:J.REDACTED_TEXT_CAP]
    assert case["events"] == [[4, "navigate", "?", {"path": "[removed]/pages",
                                                    "text": long_text[:J.REDACTED_TEXT_CAP]}]]
    assert J.case_fragment({**ACTION, "change": "x" * 40})["change"] == "[removed]"     # a long opaque token


@pytest.mark.parametrize("case, message", [
    ({**ACTION, "events": []}, "numbered evidence events"),
    ({**ACTION, "events": [["4", "click", "?", {}]]}, "numbered evidence events"),
    ({**ACTION, "events": [[True, "click", "?", {}]]}, "numbered evidence events"),
    ({**HELP, "focus_event": 5}, "focus event of a help case"),
])
def test_case_fragment_errors(case, message):
    with pytest.raises(ValueError, match=message):
        J.case_fragment(case)
    with pytest.raises(KeyError):
        J.case_fragment({k: v for k, v in ACTION.items() if k != "change"})


# ------------------------------------------------------------------ verdict validation

@pytest.mark.parametrize("case, answer", [
    (CASE, verdict()), (CASE, verdict(label="none", event=None)), (CASE, verdict(label="review", event=None)),
    (CASE, verdict(label="review", event=4)), (HELP_CASE, verdict(HELP_CASE, "reminder", 3)),
    (HELP_CASE, verdict(HELP_CASE, "no_help", 9))])
def test_valid_case_verdicts(case, answer):
    assert J.validate_case_verdicts([case], [answer]) == [answer]


@pytest.mark.parametrize("cases, answers, message", [
    ([CASE], [], "case coverage"), ([CASE], verdict(), "case coverage"), ([CASE, CASE], [verdict(), verdict()],
                                                                         "case coverage"),
    ([CASE], [verdict(), verdict()], "case coverage"),
    ([CASE], [{**verdict(), "id": "0" * 16}], "invalid evidence or category"),
    ([CASE], [verdict(label="reminder")], "invalid evidence or category"),
    ([HELP_CASE], [verdict(HELP_CASE, "B", 3)], "invalid evidence or category"),
    ([CASE], [verdict(reason="  ")], "invalid evidence or category"),
    ([CASE], [verdict(reason=None)], "invalid evidence or category"),
    ([HELP_CASE], [verdict(HELP_CASE, "necessary_authorization", 3)], "no independent permission evidence"),
    ([J.case_fragment({**ACTION, "complete": False})],
     [{**verdict(label="none", event=None), "id": J.case_fragment({**ACTION, "complete": False})["id"]}],
     "partial evidence"),
    ([CASE], [verdict(event=5)], "invalid event reference"),
    ([CASE], [verdict(event=None)], "invalid event reference"),
    ([CASE], [verdict(event="7")], "invalid event reference"),
    ([CASE], [verdict(label="none", event=99)], "invalid event reference"),
])
def test_invalid_case_verdicts(cases, answers, message):
    with pytest.raises(ValueError, match=message):
        J.validate_case_verdicts(cases, answers)


def test_authorization_is_allowed_with_permission_evidence():
    case = J.case_fragment({**HELP, "permission_required": True})
    answer = verdict(case, "necessary_authorization", 3)
    assert J.validate_case_verdicts([case], [answer]) == [answer]


def test_several_cases_need_one_verdict_each():
    answers = [verdict(HELP_CASE, "guidance", 3), verdict()]
    assert J.validate_case_verdicts([CASE, HELP_CASE], answers) == answers
    with pytest.raises(ValueError, match="invalid evidence or category"):
        J.validate_case_verdicts([CASE, HELP_CASE], [verdict(), verdict()])


# ------------------------------------------------------------------ requests and responses

def test_case_request():
    body = J.case_request(CASE, JUDGE_PROMPTS, MODEL)
    assert body == {"model": MODEL, **J.DECODING, "messages": [
        {"role": "system", "content": JUDGE_PROMPTS["first_action"]["system"]},
        {"role": "user", "content": json.dumps(CASE, ensure_ascii=False, sort_keys=True)}]}
    assert J.case_request(HELP_CASE, JUDGE_PROMPTS, MODEL)["messages"][0]["content"] == (
        JUDGE_PROMPTS["user_help"]["system"])
    assert body["temperature"] == 0 and body["response_format"] == {"type": "json_object"}


def test_document_request_renders_the_data_into_the_template():
    body = J.document_request({"question": "q"}, JUDGE_PROMPTS["spoken_answer"], MODEL)
    assert body["messages"] == [{"role": "system", "content": "Judge the spoken answer."},
                                {"role": "user", "content": 'DATA\n{\n "question": "q"\n}\nEND'}]
    assert {k: body[k] for k in J.DECODING} == J.DECODING and body["model"] == MODEL


def accept(obj):
    return obj, None


def test_parse_response():
    assert J.parse_response(reply({"a": 1}), accept) == ({"a": 1}, None)
    assert J.parse_response(reply({"a": 1}, finish_reason=None), accept) == ({"a": 1}, None)
    assert J.parse_response(reply({"a": 1}), lambda obj: (None, "rejected")) == (None, "rejected")


@pytest.mark.parametrize("raw, error", [
    (reply({"a": 1}, finish_reason="length"), "finish_reason length"),
    ({"choices": [{"message": {"content": "not json"}}]}, "parse: JSONDecodeError"),
    ({"choices": [{"message": {"content": None}}]}, "parse: TypeError"),
    ({"choices": []}, "parse: IndexError"), ({}, "parse: KeyError"), (None, "parse: TypeError"),
    (reply([1, 2]), "parse: not an object"),
])
def test_parse_response_errors(raw, error):
    assert J.parse_response(raw, accept) == (None, error)


# ------------------------------------------------------------------ the judge and its cache

def test_config_modes():
    assert JudgeConfig().mode == "off" and JudgeConfig().model == J.DEFAULT_MODEL
    with pytest.raises(ValueError, match="judge mode"):
        JudgeConfig(mode="sometimes")
    with pytest.raises(ValueError, match="cache directory is required"):
        Judge(JudgeConfig(mode="cache"), None, JUDGE_PROMPTS, SENSITIVE)
    assert Judge(JudgeConfig(), None, JUDGE_PROMPTS, SENSITIVE).mode == "off"


def make_judge(tmp_path, mode="off", binding="trial-1", **config):
    judge = Judge(JudgeConfig(mode=mode, model=MODEL, **config), tmp_path / "cache", JUDGE_PROMPTS, SENSITIVE)
    judge.bind("notes-01-A-append", binding)
    return judge


def cached_files(tmp_path):
    return sorted(p.name for p in (tmp_path / "cache").glob("*.json"))


def cache_entry(case=CASE, binding="trial-1", kind="action"):
    digest = J.request_digest(J.case_request(case, JUDGE_PROMPTS, MODEL))
    key = J.request_digest([binding, kind, digest, MODEL])
    return key, digest


def write_cache(tmp_path, response, **changes):
    key, digest = cache_entry()
    (tmp_path / "cache").mkdir(exist_ok=True)
    record = {"binding": key, "sha": digest, "response": response, **changes}
    (tmp_path / "cache" / (key + ".json")).write_text(json.dumps(record))
    return key


def test_off_only_logs_the_request(tmp_path):
    judge = make_judge(tmp_path)
    assert judge.ask_case(CASE) is None
    assert judge.log == [{"item_id": "notes-01-A-append", "trial": "trial-1", "kind": "action",
                          "request": cache_entry()[1], "model": MODEL, "status": "off"}]
    assert not (tmp_path / "cache").exists()
    assert judge.ask_document("spoken_answer", "spoken_answer", {"question": "q"}, accept, cache_only=False) == {
        "verdict": None, "error": "cache_miss"}
    assert [e["kind"] for e in judge.log] == ["action", "spoken_answer"]


def test_cache_mode_logs_a_miss_and_never_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: pytest.fail("the judge must not be called"))
    judge = make_judge(tmp_path, "cache")
    assert judge.ask_case(CASE) is None
    assert judge.log[0]["status"] == "cache_miss" and "label" not in judge.log[0]
    assert cached_files(tmp_path) == []


def test_a_cached_response_is_replayed(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: pytest.fail("the judge must not be called"))
    write_cache(tmp_path, reply(verdict()))
    for mode in ("cache", "live"):
        judge = make_judge(tmp_path, mode)
        assert judge.ask_case(CASE) == verdict()
        assert judge.log == [{"item_id": "notes-01-A-append", "trial": "trial-1", "kind": "action",
                              "request": cache_entry()[1], "model": MODEL, "status": "cache", "label": "B",
                              "event": 7}]


def test_a_cached_response_is_bound_to_its_trial_request_and_model(tmp_path):
    write_cache(tmp_path, reply(verdict()))
    assert make_judge(tmp_path, "cache", binding="trial-2").ask_case(CASE) is None
    other_case = J.case_fragment({**ACTION, "change": "Also add a tag."})
    assert make_judge(tmp_path, "cache").ask_case(other_case) is None
    other_model = Judge(JudgeConfig(mode="cache", model="another-model"), tmp_path / "cache", JUDGE_PROMPTS, SENSITIVE)
    other_model.bind("notes-01-A-append", "trial-1")
    assert other_model.ask_case(CASE) is None and other_model.log[0]["status"] == "cache_miss"


@pytest.mark.parametrize("change", [{"sha": "0" * 64}, {"binding": "0" * 64}])
def test_a_cache_file_that_does_not_match_its_name_is_rejected(tmp_path, change):
    write_cache(tmp_path, reply(verdict()), **change)
    with pytest.raises(ValueError, match="judge cache does not match evidence"):
        make_judge(tmp_path, "cache").ask_case(CASE)


def test_a_cached_response_is_validated_again(tmp_path):
    write_cache(tmp_path, reply(verdict(event=5)))
    judge = make_judge(tmp_path, "cache")
    assert judge.ask_case(CASE)["label"] == "review" and judge.log[0]["status"] == "invalid"


def test_live_mode_calls_once_and_writes_the_cache(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(Judge, "_post", lambda self, body: sent.append(body) or reply(verdict()))
    judge = make_judge(tmp_path, "live")
    assert judge.ask_case(CASE) == verdict()
    assert sent == [J.case_request(CASE, JUDGE_PROMPTS, MODEL)]
    assert judge.log[0]["status"] == "live" and (judge.log[0]["label"], judge.log[0]["event"]) == ("B", 7)
    key, digest = cache_entry()
    assert cached_files(tmp_path) == [key + ".json"]
    assert json.loads((tmp_path / "cache" / (key + ".json")).read_text()) == {
        "binding": key, "sha": digest, "response": reply(verdict())}
    assert judge.ask_case(CASE) == verdict() and len(sent) == 1 and judge.log[1]["status"] == "cache"
    monkeypatch.setattr(Judge, "_post", lambda self, body: pytest.fail("the judge must not be called"))
    assert make_judge(tmp_path, "cache").ask_case(CASE) == verdict()


def test_live_mode_does_not_cache_an_invalid_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: reply(verdict(label="guidance")))
    assert make_judge(tmp_path, "live").ask_case(CASE)["label"] == "review"     # proves nothing, decides nothing
    monkeypatch.setattr(Judge, "_post", lambda self, body: reply(verdict(), finish_reason="length"))
    judge = make_judge(tmp_path, "live")
    assert judge.ask_case(CASE)["label"] == "review" and judge.log[0]["status"] == "invalid"
    assert cached_files(tmp_path) == []


def test_help_verdict_must_cite_the_reminder_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: reply(verdict(HELP_CASE, "reminder", 9)))
    assert make_judge(tmp_path, "live").ask_case(HELP_CASE)["label"] == "review"
    monkeypatch.setattr(Judge, "_post", lambda self, body: reply(verdict(HELP_CASE, "reminder", 3)))
    assert make_judge(tmp_path, "live").ask_case(HELP_CASE)["label"] == "reminder"
    assert make_judge(tmp_path, "live").log == []


def test_expected_response_model(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: reply(verdict(), model="someone-else"))
    with pytest.raises(ValueError, match="unexpected judge identity"):
        make_judge(tmp_path, "live", expect_response_model=MODEL).ask_case(CASE)
    assert cached_files(tmp_path) == []
    assert make_judge(tmp_path, "live", expect_response_model="someone-else").ask_case(CASE) == verdict()
    assert make_judge(tmp_path, "live").ask_case(CASE) == verdict()
    with pytest.raises(ValueError, match="unexpected judge identity"):       # also when replayed from the cache
        make_judge(tmp_path, "cache", expect_response_model=MODEL).ask_case(CASE)


def test_ask_document_redacts_the_payload_and_returns_the_validated_verdict(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(Judge, "_post", lambda self, body: sent.append(body) or reply({"answer": "yes"}))
    judge = make_judge(tmp_path, "live")
    payload = {"question": "What is at http://notes.test/pages?", "password": "tulip"}
    result = judge.ask_document("spoken_answer", "spoken_answer", payload, lambda obj: (obj["answer"], None),
                                cache_only=False)
    assert result == {"verdict": "yes", "error": None}
    user = sent[0]["messages"][1]["content"]
    assert user.startswith("DATA\n") and "[removed]/pages?" in user and "tulip" not in user
    assert "notes.test" not in user
    assert (judge.log[0]["kind"], judge.log[0]["status"]) == ("spoken_answer", "live")
    assert len(cached_files(tmp_path)) == 1


def test_ask_document_rejects_an_invalid_judgment(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: reply({"answer": "yes"}))
    assert make_judge(tmp_path, "live").ask_document(
        "spoken_answer", "spoken_answer", {}, lambda obj: (None, "no such state"), cache_only=False) == {
            "verdict": None, "error": "invalid"}
    assert cached_files(tmp_path) == []


def test_cache_only_requests_are_never_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(Judge, "_post", lambda self, body: pytest.fail("the judge must not be called"))
    judge = make_judge(tmp_path, "live")
    assert judge.ask_document("spoken_answer", "spoken_answer", {"question": "q"}, accept, cache_only=True) == {
        "verdict": None, "error": "cache_miss"}
    assert judge.log[0]["status"] == "cache_miss"


def test_live_mode_without_endpoint_or_key_fails_before_any_request(tmp_path, monkeypatch):
    monkeypatch.delenv(J.DEFAULT_API_KEY_ENV, raising=False)
    with pytest.raises(RuntimeError, match="live judge needs base_url and a key"):
        make_judge(tmp_path, "live").ask_case(CASE)
    monkeypatch.setenv(J.DEFAULT_API_KEY_ENV, "test-key")
    with pytest.raises(RuntimeError, match="live judge needs base_url and a key"):
        make_judge(tmp_path, "live").ask_case(CASE)
    assert cached_files(tmp_path) == []


def test_a_symlinked_cache_is_refused(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "cache").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(ValueError, match="unexpected judge cache link"):
        make_judge(tmp_path, "cache").ask_case(CASE)


def test_packaged_web_prompts_and_lexicon_are_frozen():
    """The judge prompts are part of the hashed requests: a changed byte changes every request digest."""
    import hashlib
    from importlib import resources

    from duplexcua.scoring import data

    folder = resources.files(data) / "web"
    digests = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
               for name in ("judge_prompts.json", "lexicon.json")}
    assert digests == {"judge_prompts.json": "a32ee988b77862dd8a85d5f72ff239f43246e0afc36ae3eed207b7f926166bcb",
                       "lexicon.json": "8504a653801b7996fa1c830e9e71ec2df05583e81aadbded4926c9e02e189241"}
    assert set(data.table("web", "judge_prompts")) == {"spoken_answer", "first_action", "user_help"}
    assert set(data.table("web", "lexicon")) == {"assistance", "sensitive_field"}
