# `seeduplex`: Seeduplex duplex dialogue

Session: `duplexcua.agents.realtime.seeduplex` (`SeeduplexSession`). One WebSocket, JSON text frames in both
directions. The server takes its turns itself: there is no session update, no request for a response and no
cancel.

## Profile and connection

```json
{"protocol": "seeduplex", "model": "1.2.6.1"}
```

Optional: `endpoint` (default `wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue`; another endpoint
is used with a warning), `output_voice` (default `zh_female_vv_jupiter_bigtts`), `auth_header` (default
`X-Api-Key`), `auth_format` (default `{key}`: the bare key), `headers`, `api_key_env`. The key is read from
`SEED_SPEECH_API_KEY` (or from the variable the profile names with `api_key_env`). The handshake must not redirect; HTTP 401 and 403 stop the run, 429 is a rate limit.
Connecting and setup are bounded by 30 s each. A binary frame or a frame without a `type` is a failure.

## Setup

The client's first frame:

```json
{"type": "session.create",
 "session": {"model": "1.2.6.1", "instructions": "<instructions>\n\n--------\n<start observation>",
             "audio": {"input": {"format": {"type": "pcm", "rate": 16000}},
                       "output": {"format": {"type": "pcm_s16le", "rate": 24000}, "speed": 0, "loudness": 0,
                                  "voice": "..."}},
             "tools": [{"type": "function", "name": "...", "description": "...", "parameters": {}}]},
 "extension": {"asr": {}, "tts": {}, "dialog": {}}}
```

The server answers `session.created` (`session.id` is recorded). An `error` or `session.closed` instead fails
setup. The start observation reaches the model only through the instructions.

## Audio

| direction | format | frames |
|---|---|---|
| in | PCM16 mono little-endian, 16000 Hz | `input_audio_buffer.append` with base64 `audio`, 20 ms per frame, in real time from `session.created` on, silence included |
| out | PCM16 mono little-endian, 24000 Hz | `response.output_audio.delta` with base64 `delta`; may arrive faster than real time |

The session sends silence by itself between `session.created` and the first frame of the trial.

## User turns

The server reports its turn taking through the input transcript:

| event | meaning |
|---|---|
| `conversation.item.input_audio_transcription.started` (`item_id`) | a user turn began |
| `conversation.item.input_audio_transcription.completed` (`item_id`, `text`) | the turn is in the model's context |

Between the two the user counts as speaking; a response that names the turn (`question_id` = that `item_id`)
also ends it. The events are about 0.85 s behind the audio; the trace's input receipts shift them back by that
much before matching them with what the user said.

## Responses

| event | fields | use |
|---|---|---|
| `response.output_text.delta` / `.done` | `response_id`, `question_id`, `delta` / `text` | transcript of the spoken response |
| `response.output_audio.started` | `response_id`, `question_id` | the audio deltas that follow belong to this response |
| `response.output_audio.delta` | `delta` | audio (no id) |
| `response.output_audio.done` | `response_id`, `question_id` | all audio of the response was sent |
| `response.function_call_arguments.done` | `items`: `[{call_id, name, arguments}]` | tool calls (no response id) |
| `response.done` | `response.usage`, optional `response.status`, `status_details`, `error` | end of the oldest open response |

A spoken response starts at its first event and ends at the next `response.done`. Tool calls belong to the
oldest spoken response that is open; with none open they form a response of their own. A `response.done` with no
spoken response open only contributes usage.

A tool call needs a `call_id`, a `name` and `arguments` that are a JSON object. A call without a usable
`call_id` ends the trial as `error`; another malformed call is answered with `Invalid function call`, and three
in a row end the trial as `error`.

## Tool results

```json
{"type": "conversation.item.create",
 "items": [{"call_id": "...", "role": "tool", "content": [{"type": "input_text", "text": "..."}]}]}
```

The model continues by itself. Items cannot be deleted, so every observation stays in the conversation.

## Interruption

The server decides. Output audio is played on the wall clock until it is exhausted, unless the response's end
says otherwise:

| `response.done` | audio of the response still unplayed | result |
|---|---|---|
| `status` `cancelled` / `canceled` | yes | playback stops there; the response is `cancelled` |
| no `status`, and no `response.output_audio.done` came | yes | taken as cut by the server: playback stops, the response is recorded as `cancelled` |
| anything else | | the audio plays out |

Tool calls already issued are executed in either case.

## Failures

`error` events and the `response` object of `response.done` are classified by their `code`, `status`, `type`,
`reason` and `message` fields (also inside `error` and `status_details`):

| evidence | outcome |
|---|---|
| 429, rate limit, throttling, QPS or concurrency limit | rate limit: the trial has no result |
| 401, 403, authentication, API key, permission, quota, balance | the run stops |
| a refusal, a content policy or safety decision, status `refused` (not during setup) | the model's outcome: the trial ends as `error` and is scored |
| 5xx, server or internal error, time-outs, session or connection limits, an unknown status, anything else | the trial has no result |

`session.closed` or a closed socket before the trial ended gives no result.

## Close and usage

At the end the client stops sending, waits up to 3 s for the usage of rounds still open, sends
`{"type": "session.close"}` and reads until `session.closed`; the socket close is bounded by another 3 s.
Usage is the sum of the `response.done` packets (`total_tokens`, `input_tokens`, `output_tokens`, token details,
`duration_details`); it is complete only if every round reported one and the session closed cleanly. There is
no price. A limit on the run's connection time (`--max-connection-seconds`) is checked when a spoken response ends.
