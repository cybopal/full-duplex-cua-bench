# `delegating_realtime`: a front voice model with a delegated planner

Session: `duplexcua.agents.realtime.gpt_live` (`DelegatingRealtimeSession`).

One WebSocket carries two models. The *front model* listens and speaks on a continuous audio stream in each
direction. When something has to be done it delegates: the service starts a response of the *planner* (a text
model that has the tools) and forwards that response's events on the same socket. The client executes the
planner's tool calls, returns the results and asks for the planner's next response. A server that implements
the messages below can be evaluated through this session.

## Profile and connection

```json
{"protocol": "delegating_realtime", "model": "gpt-live-1.1", "planner": "gpt-6-luna"}
```

Optional: `endpoint` (default `wss://api.openai.com/v1/live/sessions`), `output_voice` (default `marin`),
`transcript_split_rule` (`consecutive` or `gap`), `transcript_gap_s` (0.5), `voice_gap_s` (0.5),
`voice_peak_min` (0.02), `api_key_env`, `auth_header`, `auth_format`, `headers`. The key is read from `OPENAI_API_KEY` (or from the variable the profile names with `api_key_env`) and
sent as `Authorization: Bearer` unless the profile says otherwise. The session was developed against the front
model and voice above and the planners `gpt-6-luna` and `gpt-6-astra`; other values, and another endpoint, are
used with a warning (a planner without a known price gives no cost estimate).

The handshake must not redirect. Connecting and setup have 30 s each. All frames are JSON text; a binary
frame, a frame that is not JSON, or one without a string `type` is a failure.

## Setup

The client sends one frame and waits for `session.started`:

```json
{"type": "session.start", "event_id": "event_start", "session": {
  "model": "<front model>",
  "audio": {"format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": "<voice>"}},
  "instructions": "<front model instructions>",
  "delegation": {"type": "responses", "responses": {
    "model": "<planner>", "tool_choice": "auto",
    "instructions": "<planner instructions>\n\n--------\n<start observation>",
    "tools": [{"type": "function", "name": "...", "description": "...", "parameters": {}, "strict": false}]}}}}
```

The front model's instructions tell it to narrate and to hand every task, change and stop request to the
planner; it gets no observation. The planner's instructions hold the context line, the operating rules and,
after the separator, the start observation. `session.started.session` may echo the configuration: a field it
does not echo stays unknown, a field that contradicts the request fails the setup (tools are compared by name
and parameter schema, in any order).

## Audio

| direction | message | content |
|---|---|---|
| client to server | `session.input_audio.append` `{audio}` | base64 PCM16 mono 24 kHz, 100 ms per frame, sent in real time from the start of the trial, silence included |
| server to client | `session.output_audio.delta` `{delta}` | base64 PCM16 mono 24 kHz: one continuous stream, silence included, an even number of bytes per frame |
| server to client | `session.output_transcript.delta` `{delta, start_ms, end_ms}` | a fragment of what the front model says, with its position in the output stream |
| server to client | `session.input_transcript.delta` `{delta, start_ms, end_ms}` | a fragment of what the user said, with its position on the session clock |

Transcript positions must be finite, non-negative and ordered (`end_ms >= start_ms`).

The output stream has no items and no responses. The benchmark finds *voice runs* in it: a run opens with a
frame whose peak is at least `voice_peak_min` of full scale and stays open while voiced frames keep arriving
within `voice_gap_s` and its audio is still playing. Each run is recorded as a response of its own
(`live_voice/<n>`) with one playback item. Output transcript fragments are attributed to the run that was
playing at their position plus 900 ms (the transcript runs ahead of the audio), once the trial is over.

## The user's turn

There are no voice activity events. Input transcript fragments are grouped into segments: with
`transcript_split_rule` = `consecutive` a segment ends with the first other server frame, with `gap` after
`transcript_gap_s` without a fragment (the gap ends a segment under both rules). The user counts as speaking
while a segment is open; the planner is not asked for a response during that time. A segment spans from its
first fragment's `start_ms` to its last fragment's `end_ms`, counted from the arrival of `session.started`,
and is what the input receipts in the trace are computed from.

Playback is never cut when the user speaks: this session does not send an interruption, and buffered speech of
the front model plays out.

## Delegation and tool calls

| server message | meaning |
|---|---|
| `session.delegation.created` `{delegation: {id, response_id?}}` | the front model handed work to the planner; until the planner's response starts the model does not count as quiet. An id may be used once |
| `response.event` `{delegation_id, event: {type: "response.created", response: {id}}}` | a planner response started. One response at a time per delegation |
| `response.event` ... `response.output_item.done` `{item: {type: "function_call", call_id, name, arguments}}` | the planner issued a tool call |
| `response.event` ... `response.completed` / `response.failed` / `response.incomplete` `{response: {id, status, usage}}` | the planner response ended |

Other standard streaming events of the planner response (`response.in_progress`, `response.output_item.added`,
`response.output_text.delta`, `response.function_call_arguments.delta`, ...) are accepted and ignored.

Tool calls are executed only when their response has **completed**, in the order issued, one at a time; the
calls of a failed or incomplete response are never run. A call without a usable id, or with an id used before,
ends the trial as `error`; a call with an unusable name or arguments that are not a JSON object is answered
with an error text (three in a row end the trial). Each result is returned with

```json
{"type": "response.item.create", "event_id": "dcx_live_<n>",
 "item": {"type": "function_call_output", "call_id": "...", "output": "<text>"}}
```

and when every call has been answered, no planner response is running or announced and the user is not
speaking, the client asks for the planner's next response:

```json
{"type": "response.create", "event_id": "dcx_live_<n>"}
```

Observations stay in the planner's context as returned; the client does not edit the history.

A failed planner response whose reason is the model's own (`max_output_tokens`, `content_filter`, `refusal`,
...) is counted; three in a row end the trial as `error`.

## Completion

The completion tool is answered (`Task completion recorded.`) instead of ending the trial at once, because the
front model speaks independently of the planner: the trial ends 8 s after the completion call, once the audio
still buffered has played. Calls that follow the completion call in the same planner response are answered
without being executed, and no further planner response is requested.

## Errors and close

| server message | consequence |
|---|---|
| `error` or a failed / incomplete planner response naming an account problem (`invalid_api_key`, `insufficient_quota`, 401, 403, ...) | the run stops |
| ... naming a rate limit | the trial has no result |
| ... naming a server problem (`server_error`, 5xx) | the trial has no result |
| ... with a model reason | counted as a failed response (above) |
| anything else, an undocumented event whose name or status looks terminal, an unknown response status, an unknown close reason | protocol failure: the trial has no result |
| `session.closed` `{reason: "content"}` | the model's outcome: the trial ends as `error` |
| `session.closed` with another reason, or the socket closing | the trial has no result |

Undocumented events that do not look terminal are counted and ignored. Among several failures of one session
the account's counts first, then a rate limit.

At the end the client sends `{"type": "session.close"}` and reads until `session.closed` (at most 3 s), whose
`usage` is the final one. A failure first seen in these last frames still invalidates the trial.

## Usage

`session.usage.updated` and `session.closed` carry `usage.seconds`, a cumulative count of billable seconds of
the front model (the newest value counts). Each completed planner response carries `response.usage` with
`input_tokens`, `output_tokens` and `input_tokens_details.cached_tokens`. The session reports both, and a cost
estimate when the planner's prices are known. Usage is complete when the final `session.closed` carried the
seconds and every planner response reported its tokens. A limit on the run's connection time
(`--max-connection-seconds`) is checked on every tick.

## What the trace holds

`response_start` / `response_end` for every planner response and every voice run; `input_transcript` for every
input fragment (`item_id` is its segment, the receipt is on the segment's last fragment); `agent_speech` and
`agent_speech_played` per voice run, written when the trial ends, with the time the run's playback ended;
`x.delegating_realtime.*` for anchors (`session_started`, `first_audio_append`), delegation contexts, tool
outputs sent and undocumented events. Screenshots are not stored for this protocol, only their digest.
