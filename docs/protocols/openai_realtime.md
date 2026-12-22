# `openai_realtime`: the Realtime wire format

Session: `duplexcua.agents.realtime.openai` (`OpenAIRealtimeSession`, and `CompatibleRealtimeSession` when the
model profile names an `endpoint`). This page lists what a server must implement to be evaluated through it.

## Profile and connection

```json
{"protocol": "openai_realtime", "model": "your-model", "endpoint": "wss://your-server.example/v1/realtime"}
```

| field | meaning |
|---|---|
| `model` | sent as `?model=<model>` on the WebSocket URL |
| `endpoint` | `ws://` or `wss://` URL without query, fragment or credentials; omitted for the official endpoint |
| `output_voice` | optional voice name |
| `api_key_env` | name of the environment variable that holds the key; default below |
| `auth_header`, `auth_format`, `headers` | how the key is presented; default `Authorization: Bearer <key>` |

The key is read from the variable named by `api_key_env`; without it, from `DUPLEXCUA_MODEL_API_KEY`
(`OPENAI_API_KEY` on the official endpoint). A compatible
endpoint must not redirect the handshake and must finish setup within 30 s. All frames are JSON text frames.

## Setup

1. Server sends `session.created`.
2. Client sends `session.update` with
   `{"type": "realtime", "instructions", "output_modalities": ["audio"], "audio": {"input": {"format":
   {"type": "audio/pcm", "rate": 24000}, "turn_detection": {"type": "server_vad", "create_response": true,
   "interrupt_response": true}}, "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice"}},
   "tools": [{"type": "function", "name", "description", "parameters"}], "tool_choice": "auto"}`.
3. Server answers `session.updated` with the session. A compatible endpoint must echo the model, `type`,
   `output_modalities`, both audio formats, the three turn-detection values and, if it echoes tools, the same
   tool names; a contradiction fails the setup.
4. Client creates the start observation as a user message (`conversation.item.create`, item id `dcx_page0`,
   one `input_text` part, plus an `input_image` part when the observation has a screenshot). Server confirms
   with `conversation.item.added` or `conversation.item.created`.

## Audio

| direction | format |
|---|---|
| in | `input_audio_buffer.append` with base64 PCM16 mono 24 kHz, 100 ms per frame, sent continuously in real time (silence included) from the start of the trial |
| out | `response.output_audio.delta` with base64 PCM16 mono 24 kHz, carrying `response_id` and `item_id` |

## Server events the session reads

| event | fields used |
|---|---|
| `input_audio_buffer.speech_started` / `.speech_stopped` | `item_id`, `audio_start_ms` / `audio_end_ms` (positions in the input stream) |
| `response.created` | `response.id` |
| `response.output_item.added` | `item.id`, `item.type` |
| `response.output_audio.delta`, `response.output_audio.done` | `response_id`, `item_id`, `delta` |
| `response.output_audio_transcript.delta` | `item_id`, `delta` |
| `response.output_item.done` | message items: `id`, `status`, `content[].transcript`; function calls: `id`, `status` = `completed`, `call_id`, `name`, `arguments` (JSON text) |
| `response.done` | `response.id`, `status` (`completed`, `cancelled`, `failed`, `incomplete`), `status_details`, `usage`, `output[].id` |
| `conversation.item.truncated` | `item_id`, `audio_end_ms` |
| `error` | `error.type`, `code`, `message`, `param`, `event_id` |

Other events are ignored.

## Turn taking and interruption

The server detects speech itself. When the user stops, it creates a response (`create_response`); when the user
starts speaking during a response, it cancels that response (`interrupt_response`).

On `speech_started` the benchmark stops its simulated playback and tells the server what was heard:

* the item that was playing: `conversation.item.truncate` with `content_index` 0 and `audio_end_ms` = played
  milliseconds;
* every item that had not started playing: `conversation.item.delete`.

Audio of the interrupted response that arrives later is discarded.

## Tool calls

A completed `function_call` item is executed, one call at a time. Its result is returned as
`conversation.item.create` with a `function_call_output` item (`id` `dcx_oNNNN`, `call_id`, `output` text).
After the results the client sends `response.create` (event id `dcx_rcN`) when no response is active or
requested, no call is open and the user is not speaking. An `error` whose `event_id` is that id refuses the
request and the session goes on.

Only the newest observation stays in the conversation. When a result carries one, the client deletes the start
item, and replaces the previous result that carried one: `conversation.item.delete`, then
`conversation.item.create` with `previous_item_id` = the function-call item, id `<old id>f`, and the
observation replaced by a one-line note. A server must accept client-assigned item ids, `previous_item_id` and
deletion of items.

When the trial's outcome is decided while a response is active, the client sends `response.cancel` and waits
up to 3 s for that response's `response.done`.

## Errors and usage

`error.type` / `error.code` values `insufficient_quota`, `invalid_api_key`, `authentication_error`,
`permission_error` stop the run; `server_error`, `api_error`, `session_expired` and anything containing
`rate_limit` invalidate the trial (it can be repeated). The same applies to the `status_details.error` of a
failed response. Every other error is recorded and the session goes on; three failed responses in a row end the
trial as `error`. HTTP 401 / 403 at the handshake stop the run, 429 is a rate limit.

`response.done.response.usage` is read with the Realtime token fields (`input_token_details`,
`output_token_details`, `cached_tokens_details`). A cost is computed only for models with a built-in price
table.
