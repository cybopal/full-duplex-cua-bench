# Cascade protocol

A cascaded agent is assembled from three servers that you run yourself: a speech recogniser, an
OpenAI-compatible chat server and a speech synthesiser. The session (`duplexcua.agents.reference.cascade`) does the rest
on the client: voice activity detection, turn taking, the conversation, interruption and sentence-by-sentence
synthesis. This page is the contract your servers must meet.

## Model profile

```json
{"protocol": "cascade", "model": "my-model", "endpoint": "http://llm.example:8000/v1",
 "asr_url": "http://speech.example:8100"}
```

| field | meaning | default |
|---|---|---|
| `model` | model name sent in every chat request | required |
| `endpoint` | base URL of the chat server; `/models` and `/chat/completions` are appended | required |
| `asr_url` | base URL of the recogniser | required |
| `tts_url` | base URL of the synthesiser | `asr_url` |
| `auth` | `none` or `bearer`: whether the chat server is sent a key | `none` |
| `api_key_env` | with `auth: bearer`: name of the environment variable that holds the key | `DUPLEXCUA_MODEL_API_KEY` |
| `auth_header`, `auth_format` | header name and value template (`{key}`) used for the key | `Authorization`, `Bearer {key}` |
| `headers` | further headers for the chat server (no secrets: they are stored with the profile) | none |
| `enable_thinking` | `true` / `false`: sent as `chat_template_kwargs.enable_thinking`; `null`: not sent | `false` |

The key is read from the environment when the session starts and is never written. It is sent to the chat
server only, never to the speech servers. URLs must be `http` or `https` without credentials, query or fragment.

If the chat server does not list `model` under `GET /models`, the session warns and goes on (the warning is
stored in `meta.json` under `session.notes.warnings`); a server that rejects the model then fails the first
request.

## Common rules

- All bodies are JSON. Every answer other than HTTP 200 is a failure of the trial's infrastructure (the trial
  gives no result and may be repeated); 401 and 403 stop the run. Redirects are refused.
- No request is retried: a retry would change the timing of the trial.
- Audio is PCM16 mono little-endian, base64 in JSON.

## Speech servers

### `GET /info`

Any JSON object describing the server; it is stored with the trial. If it has `tts.voice_ref`, that value is
recorded as the session's voice. Called once on `asr_url` and, when different, once on `tts_url`, before the
trial clock starts.

### `POST /asr`

```json
{"audio_b64": "<PCM16 mono>", "sample_rate": 16000, "language": "English"}
```

`language` is `English` or `Chinese`, from the item's language. The audio is one user turn: from 0.5 s before
its first speech window to the moment the end of the turn was detected. Answer:

```json
{"text": "open the first message", "language": "English", "compute_s": 0.21, "queue_s": 0.0}
```

`text` may be empty; the turn then adds no message but is still answered. `compute_s` and `queue_s` are
optional and only recorded.

### `POST /tts`

```json
{"text": "Sure, opening it.", "language": "English", "group": "3f0c.../resp001"}
```

One request per sentence of a reply (a long first sentence is cut after its first clause). `language` is
`Chinese` when the text has CJK characters, else `English`. `group` identifies the reply; it is unique across
sessions. Requests of one session arrive one at a time. Answer:

```json
{"audio_b64": "<PCM16 mono>", "sample_rate": 24000, "duration_s": 0.85, "compute_s": 0.6, "queue_s": 0.0}
```

Any `sample_rate` is accepted. For a group that was cancelled the server answers `{"cancelled": true}` instead
(for the request that is running and for every later request of that group).

### `POST /tts/cancel`

```json
{"group": "3f0c.../resp001"}
```

Sent when the user interrupts a reply that is being synthesised, and when a trial ends. The server stops the
running synthesis of the group as soon as it can and skips the group's queued requests. Answer: a JSON object,
recorded without its `group` field, for example `{"group": "...", "running": true}`. At the end of a trial the
session waits at most 3 s for this answer.

## Chat server

`GET {endpoint}/models` once before the trial, then `POST {endpoint}/chat/completions` for every response:

```json
{"model": "my-model", "messages": [...], "tools": [...], "tool_choice": "auto",
 "temperature": 0.0, "max_tokens": 1024, "chat_template_kwargs": {"enable_thinking": false}}
```

The server must support tool calling with `tool_choice: "auto"` and return a non-streamed completion;
`choices[0].message.content`, `choices[0].message.tool_calls`, `choices[0].finish_reason` and `usage` are read.

`tools` are the environment's tools and `finish_task`, in the chat-completions form
(`{"type": "function", "function": {"name", "description", "parameters"}}`).

`messages` is the conversation:

1. `system`: the benchmark's instructions.
2. `user`: the start page (left out once a tool result carries a newer observation).
3. One `user` message per user turn with a non-empty transcript.
4. `assistant` messages with the reply text and `tool_calls`. After an interruption the text is cut to what the
   user heard; a reply with neither text nor calls is removed.
5. `tool` messages (`tool_call_id`, `name`, `content`). Only the newest observation is sent in full: in every
   older tool result the part from `### Snapshot` on is replaced by `[snapshot of an earlier turn omitted]`.
   When a message has to follow a call that is still running, a placeholder tool message is inserted first and
   later replaced in place by the real result, so a call is always directly followed by its result.

A response is requested after every user turn (also an empty one) and after tool results once no call is open
and the user is not speaking. HTTP 400 whose text mentions the context length (`context length`,
`maximum model length`, `max_model_len`) counts as a failed response of the model; three in a row end the trial
as `error`. Any other 400 is a defect of the request or the deployment and ends the trial without a result.

## Turn taking on the client

Silero VAD on 512-sample windows of the 16 kHz input (threshold 0.5, release 0.35, at least 0.05 s of speech to
start, 0.55 s of silence to end, 0.5 s end-of-turn delay). It needs the optional packages `silero-vad` and
`onnxruntime`. Every detected start of speech, background speech included, interrupts the agent.
