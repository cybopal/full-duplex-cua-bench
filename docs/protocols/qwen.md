# Qwen protocols

Two sessions talk to Qwen models on DashScope, and to any server that speaks the same wire format:

| protocol | session | what it is |
|---|---|---|
| `qwen_realtime` | `duplexcua.agents.realtime.qwen` | Qwen-Omni-Realtime: responses, output items and server voice activity detection, close to the OpenAI Realtime format |
| `qwen_live` | `duplexcua.agents.realtime.qwen_live` | Qwen Audio Live: one continuous duplex audio session with client-side tools |

This page says what the sessions send and what a compatible server must send back.

## Model profile

```json
{"protocol": "qwen_realtime", "model": "qwen3.8-omni-flash-realtime", "host": "your-workspace.example"}
```

| field | meaning | default |
|---|---|---|
| `model` | model id. `qwen_realtime`: put in the URL. `qwen_live`: sent in `session.update`; the URL names the service model `qwen-audio-3.1-live` | required |
| `host` | DashScope workspace host name; the URL is `wss://<host>/api-ws/v1/realtime?model=<model>` or `wss://<host>/api-ws/v1/live?model=qwen-audio-3.1-live` | one of `host`, `endpoint` |
| `endpoint` | full `ws://` or `wss://` URL of a compatible server, without query; the same query is appended | one of `host`, `endpoint` |
| `output_voice` | voice name | `Tina` (`qwen_realtime`), `yunshu` (`qwen_live`) |
| `page` | where the start observation goes: `user_item` (a user message) or `instructions` (appended to the instructions) | `user_item` (`qwen_realtime`), `instructions` (`qwen_live`) |
| `delegation` | `qwen_live` only: `client` (the model hands tasks to the client's tools) or `none` | `client` |
| `api_key_env` | name of the environment variable that holds the key | `DASHSCOPE_API_KEY` |
| `auth_header`, `auth_format` | header name and value template (`{key}`) for the key | `Authorization`, `Bearer {key}` |
| `headers` | further handshake headers (no secrets: they are stored with the profile) | none |

The key is read from that variable when the session starts and is never written. A `host` that is not a
`*.aliyuncs.com` name is allowed; the session warns (the text is stored in `meta.json` under
`session.notes.warnings`). Redirects of the handshake are refused.

**Private strings.** With `host`, the key, the host name, its first label and the id in
`DASHSCOPE_WORKSPACE_ID` (optional) identify the account. They are replaced (`***` for the key, `<WS>` for the
others) in everything the session sends to the model (instructions, observations, tool results), reports or
logs, and in tool-call arguments it receives. With `endpoint` only the key is replaced.

## Common rules

- Frames are JSON text frames with a non-empty string `type`. A binary frame, invalid JSON or a frame whose
  fields are unusable ends the trial without a result (failure kind `protocol`).
- Audio in: PCM16 mono 16 kHz, base64, in 20 ms frames (640 bytes), continuously from the start of the trial,
  silence included, at least 18 ms apart. Audio out: PCM16 mono 24 kHz, base64.
- Setup (connect, `session.created`, `session.update`, `session.updated`, the start observation) must finish
  within 30 s. At the end the session waits at most 3 s for the server's last frames, then closes the socket.
- Errors. An error whose code, type or reason says `DataInspectionFailed`, `content_filter` or `moderation` is
  a content decision: the model's own outcome, the trial ends as `error` and is scored. Any other error ends
  the trial without a result: HTTP status 401/402/403 or an account code (`InvalidApiKey`, `Unauthorized`,
  `AccessDenied`, `Arrearage`, `InsufficientBalance`, ...) stops the run; status 429 or a rate-limit code
  (`Throttling`, `RateQuota`, `rate limit`, `too many requests`) is a rate limit; everything else is a
  provider failure. Codes are read before messages.
- A provider failure seen while the connection is being closed still invalidates the trial.
- Connection time is what to watch: `duplexcua run --max-connection-seconds N` limits it across the trials of a
  run, checked on every tick. There is no limit by default.
- Screenshots of the application are not stored for these protocols, only their digests.

## Qwen Realtime

### Setup

| client | server |
|---|---|
| (connects) | `session.created` with a `session` object |
| `session.update` with `session` (below) | `session.updated` with the session as configured |
| `conversation.item.create` with a user `message` holding the start observation as `input_text` (`page = user_item`) | `conversation.item.created` or `conversation.item.added` |

```json
{"modalities": ["text", "audio"], "instructions": "...", "voice": "Tina",
 "input_audio_format": "pcm", "output_audio_format": "pcm",
 "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
 "turn_detection": {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300,
                    "silence_duration_ms": 800, "create_response": true, "interrupt_response": true},
 "tools": [{"type": "function", "name": "...", "description": "...", "parameters": {}}], "tool_choice": "auto"}
```

### During the trial

Client frames: `input_audio_buffer.append` (`audio`), `conversation.item.create` with a `function_call_output`
item (`call_id`, `output`), `response.create` (`event_id` `dcx_rc<n>`). Nothing else is sent: the conversation
is never edited, and a barge-in only stops playback on the client.

Server frames the session acts on:

| frame | required fields | effect |
|---|---|---|
| `input_audio_buffer.speech_started` / `speech_stopped` | `item_id`, `audio_start_ms` / `audio_end_ms` (position in the uploaded audio) | the user's speech; a start stops playback |
| `response.created` | `response.id` | a response began |
| `response.output_item.added` | `item.id`, `item.type` | |
| `response.audio.delta` or `response.output_audio.delta` | `item_id`, `delta` (PCM16 base64), `response_id` | output audio |
| `response.audio_transcript.delta` / `.done`, `response.text.delta` / `.done` | `item_id` | the item's text |
| `response.audio.done`, `response.output_item.done` (message) | `item_id` / `item.id` | the item's audio is complete; its text is the item's transcript |
| `response.output_item.done`, or `conversation.item.created` / `.added`, with a completed `function_call` item | `call_id`, `name`, `arguments` (JSON text) | a tool call; announcing it twice issues it once |
| `conversation.item.created` / `.added` with a `function_call_output` item | `call_id` | the tool result is in the context |
| `response.done` | `response.id`, `response.status` (`completed`, `failed`, `cancelled`, `incomplete`), optional `usage`, `output`, `status_details` | the response ended |
| `conversation.item.input_audio_transcription.*` | `item_id` and `transcript`, `text` or `delta` | recorded only |
| `error` | `error` with a `code`, `message` or `type` | see below |

Unknown frame types are recorded and ignored.

**Continuation.** After tool results the session sends `response.create` when no response is active or
requested, every issued call has been answered and the user is not speaking. The server answers the user's
turns by itself (`create_response`).

**Tool results after a barge-in.** When the user speaks while a tool runs, the server may drop the call. Two
replies of the server are then not failures:

- to the tool result, `error` with `type = invalid_request_error`, `param = call_id` and message
  `Unknown function call id: <call_id>`, provided the user's input (a `speech_started`, or a user item) came
  after the call and before the result was sent and the server had not confirmed the result;
- to `response.create`, `error` with `type = invalid_request_error`, `param = response`, the request's
  `event_id` and a message containing `cancelled by new input`.

While every result that waits for a response belongs to such an interrupted, unconfirmed call, the session
requests no response: the server either confirms a result (then the response is requested) or rejects it, or
it answers the user's new turn.

**Usage.** `response.done` may carry `usage` with `total_tokens`, `input_tokens`, `output_tokens` and
`input_tokens_details` / `output_tokens_details` (or `*_token_details`) holding `text_tokens`, `audio_tokens`,
`image_tokens`. Token totals and a cost estimate in CNY (known models only) are stored in `meta.json`.

**A failed response** ends the trial: as `error` when it is a content decision, without a result otherwise.

## Qwen Live

### Setup

| client | server |
|---|---|
| (connects) | `session.created` |
| `session.update` with `event_id` and `session` (below) | `session.updated` with the session as configured |
| `session.item.create` with a user `message` holding the start observation (`page = user_item`) | (none awaited) |

```json
{"model": "qwen-audio-4.0-realtime-preview", "voice": "yunshu", "modalities": ["text", "audio"],
 "input_audio_format": "pcm", "output_audio_format": "pcm", "turn_detection": {"type": "duplex"},
 "instructions": "...", "tools": [{"type": "function", "name": "...", "description": "...", "parameters": {}}],
 "delegation": {"type": "client"}}
```

The echo in `session.updated` may omit fields; a field it contradicts fails the setup (tools are compared by
name in any order, their parameter schemas as a whole). With `page = instructions` the start observation
follows the instructions after a separator line.

### During the trial

Client frames: `session.input_audio.append` (`audio`), `session.item.create` with a `function_call_output`
item, and `session.close` at the end. Every frame but the audio carries an `event_id` (`qwen_live_<n>`).

Server frames:

| frame | required fields | effect |
|---|---|---|
| `session.output_audio.delta` | `delta` (PCM16 base64) | the next piece of one continuous output stream |
| `session.output_transcript.delta` | `delta`, `start_ms`, `end_ms` (positions in the output stream) | text of the model's speech |
| `session.input_transcript.delta` | `delta`, `start_ms`, `end_ms` (milliseconds since `session.updated` arrived) | what the service heard |
| `session.event` with `event.type` `response.output_item.added` / `.done` and a `function_call` item (`call_id`, `name`, `arguments`) | | a tool call; the same `call_id` is issued once |
| `session.usage.updated`, `session.closed` | `usage.seconds` (cumulative); `reason` of the close | usage; a close with `reason = content` is a content decision, any other close before the end is a failure |
| `session.delegation.created` | `delegation_id`, `offset_ms` | recorded only |
| `error`, or a `response.event` / `session.event` whose inner event is `error`, `response.failed` or has status `failed` | error details | a content decision or a failure (common rules) |

There are no responses, output items or voice activity events on the wire. The benchmark derives them:

- **Voice runs.** The output stream is cut into runs: a run opens with a packet whose peak is at least 0.02 of
  full scale and closes after 0.5 s without one (by arrival, or by position in the stream). Each run is one
  response `qwen_voice/<n>` with one audio item `qwen_voice/<n>/pcm`; audio outside a run is not played. When
  the trial is over, each transcript fragment goes to the run its position falls in, if that part was played.
- **Tool calls.** Each call gets a response of its own, `qwen_tool/<n>`. The model continues by itself after a
  result. A call whose arguments are not a JSON object, or without a name, is answered with a fixed text;
  three in a row end the trial as `error`.
- **Input.** Transcript fragments are grouped into segments `qwen_segment/<n>` (same start, no other frame in
  between, at most 0.5 s apart). A segment counts as received at its last fragment and belongs to the user
  utterances it overlaps on the trial clock, using the arrival of `session.updated` as position zero.
- **Completion.** The completion tool is answered with `Task completion recorded.` and the trial ends 5 s
  later, so that the model can finish speaking.

**Usage.** The cost estimate is `usage.seconds` at the service's per-second price, with a floor of 3 s; the
usage is final when it came with `session.closed`.

## Records

Every frame is passed to the session's frame log (`frames.jsonl`, when the runner is given a writer), with
audio in full. Qwen Live additionally writes every server frame to the trace as `x.qwen_live.server_frame`
(output audio by size only), because the service gives no other evidence of what it heard and said.
