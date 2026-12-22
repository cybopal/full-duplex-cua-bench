# Nemotron voice chat (`nemotron`)

What a server must implement to be evaluated through `duplexcua.agents.realtime.nemotron.NemotronSession`:
a realtime WebSocket service that takes one continuous audio stream and answers with one continuous audio
stream, transcripts and function calls. The session is used on the Web suite with text observations.

## Model profile

```json
{"protocol": "nemotron", "model": "nemotron-voicechat", "endpoint": "ws://your-server:9000/v1/realtime"}
```

`endpoint` is a `ws://` or `wss://` URL. No credential is sent unless `DUPLEXCUA_MODEL_API_KEY` (or the variable named by `api_key_env`) is set; the
optional fields `auth_header`, `auth_format` and `headers` say how it is presented (default
`Authorization: Bearer <key>`).

## Connection and setup

1. The client opens the WebSocket. All frames are JSON text frames with a `type`.
2. The server sends `session.created`.
3. The client sends `session.update` with `session`:
   - `instructions`: the system instructions, a blank line, then the start observation (the page the task
     starts on). Everything is ASCII. Instructions plus the rendered tool list are kept within 32000
     characters: the start observation is cut and ends with `\n...[truncated]` when it does not fit.
   - `audio.input.format` and `audio.output.format`: `{"type": "audio/pcm", "rate": 24000}`.
   - `tools`: a list of `{"type": "function", "name", "description", "parameters"}` (JSON Schema, ASCII).
4. The server answers `session.updated` with the `session` it configured; `session.tools` is a list of tool
   objects or that list as JSON text. Connection and setup each have 30 s.

An `error` frame during setup fails the trial without a result.

## Audio

| direction | frame | format |
|---|---|---|
| client to server | `input_audio_buffer.append` with `audio` (base64) | PCM16 mono little-endian, 24 kHz, 80 ms per frame, sent in real time from the start of the trial, silence included |
| server to client | `response.output_audio.delta` with `delta` (base64) | PCM16 mono little-endian, 24 kHz, any packet size |

Output audio has no item boundaries. The client finds the spoken responses itself:

- a packet whose peak is at least 1 % of full scale is voiced; a voiced packet (or transcript text) opens a
  response, and only voiced packets are played back to the user;
- a response closes after 10 silent packets, after 3 silent packets once its final transcript has arrived,
  after 10 silent packets from its final transcript when it had no audio, or at `response.done`.

A server should therefore keep sending silent packets between utterances, or send `response.done` when an
utterance is over.

## Transcripts

| frame | fields | use |
|---|---|---|
| `response.output_audio_transcript.delta` | `delta` | text of the utterance being spoken |
| `response.output_audio_transcript.done` | `transcript` | its final text |
| `conversation.item.input_audio_transcription.completed` | `item_id`, `transcript` | recorded only |

A final transcript may arrive after the next utterance began. It is given to the oldest utterance that closed
without one, unless it extends the text of the utterance now open more closely. An utterance whose final
transcript never arrives is scored with the text of its deltas.

## Turn detection and interruption

The server reports the user's speech with `input_audio_buffer.speech_started` and
`input_audio_buffer.speech_stopped` (`item_id`, and `audio_start_ms` / `audio_end_ms`: the position in the
input stream). Without a position the client assumes the event is 0.85 s late. These events say when user
speech reached the model; a server that does not send them cannot be credited with having received the
user's words.

The client never cuts playback and sends nothing when the user speaks over the agent: whatever audio the
server has sent is played to its end. A server that wants to yield to the user stops sending voiced audio.

## Tool calls

The server issues a call with `response.function_call_arguments.done` (`call_id`, `name`, `arguments` as JSON
text; `item_id` optional). The client executes calls one at a time and returns each result with

```json
{"type": "conversation.item.create",
 "item": {"type": "function_call_output", "call_id": "...", "output": "{\"result\": \"<ASCII text>\"}"}}
```

The model continues by itself after a result; the client never asks for a response. A result that describes
the page carries the full page snapshot; earlier snapshots are not removed from the model's context.
`finish_task` declares the task complete; its result is returned only when the completion is not accepted yet
(the user is still speaking, or a question may still be answered).

## Errors and the end of a session

- `error` with `error.type` or `error.code` of `internal_error`, `inference_timeout`, `inference_error`,
  `session_timeout`, `infra_error`, `instructions_too_long`, `server_error`, `api_error`, an authentication or
  quota code, or any rate-limit code: the trial ends without a result. Any other `error` is recorded and the
  trial goes on.
- `session.end` or a closed socket before the trial ended: no result.
- At the end the client sends `session.close` and reads until `session.end` (its `stats` are kept), then
  closes the socket; the whole close is bounded by 3 s.

The service reports no usage; none is recorded.
