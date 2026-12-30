# Write a realtime server for your model

The benchmark defines no wire format of its own. It speaks several existing ones through adapters; [Connect your agent](models.md#realtime-protocols) lists them.

- **Your server already follows one of them.** Use that protocol and skip this page.
- **You have a model but no interface yet.** We suggest the OpenAI Realtime API, which is widely implemented. OpenAI's documentation describes the API. This page lists the part of it that the benchmark uses: any server that implements this part can be evaluated.
- **You want a format that is not supported.** [Write an adapter](extending.md#add-a-protocol).

The rest of this page is for a server that follows the OpenAI Realtime API. Its profile is [`openai_realtime.yaml`](../configs/examples/openai_realtime.yaml) with your server's address as `endpoint`.

## Where a server usually fails

Three requirements go beyond streaming audio in and out. A server that lacks one of them cannot be evaluated.

- **Server-side turn detection.** The server detects the user's speech itself, starts a response when the user stops and cancels its response when the user starts speaking. The benchmark never commits the audio buffer and does not ask for the first response of a turn.
- **Conversation items the client controls.** The server accepts item IDs assigned by the client, `previous_item_id`, and the deletion and truncation of items.
- **A confirmed session.** The server confirms the session configuration by sending back the values it received. If a value is missing or differs, setup stops.

## Connection

The benchmark opens `<endpoint>?model=<model>` and sends the key as `Authorization: Bearer <key>`, unless the profile [says otherwise](models.md#write-the-model-profile). The handshake must not redirect. Setup must finish within 30 s. Every frame is a JSON text frame.

## Setup

1. The server sends `session.created`. If it names a model, the name must be the profile's `model`.
2. The benchmark sends `session.update` with these values:

   | Field | Value |
   | --- | --- |
   | `type` | `realtime` |
   | `output_modalities` | `["audio"]` |
   | `audio.input.format`, `audio.output.format` | `{"type": "audio/pcm", "rate": 24000}` |
   | `audio.input.turn_detection` | `{"type": "server_vad", "create_response": true, "interrupt_response": true}` |
   | `audio.output.voice` | the profile's `output_voice`; absent when the profile has none |
   | `instructions` | the benchmark's instructions |
   | `tools`, `tool_choice` | function tools with `name`, `description` and `parameters`; `auto` |

3. The server answers `session.updated` with the session. It must contain the model, `type`, `output_modalities`, both audio formats and the three turn-detection values, all as sent. If it contains a voice or tools, the voice and the tool names must be the ones sent.
4. The benchmark creates the first page text as a user message: `conversation.item.create` with item ID `dcx_page0` and one `input_text` part. The server confirms with `conversation.item.added` or `conversation.item.created`.

## Audio

| Direction | Event | Format |
| --- | --- | --- |
| To the server | `input_audio_buffer.append` | base64 PCM16 mono 24 kHz, 100 ms per frame |
| From the server | `response.output_audio.delta` | base64 PCM16 mono 24 kHz, with `response_id` and `item_id` |

Input audio is sent continuously in real time from the start of the trial, silence included. The server may send output audio faster than real time; the benchmark plays it at real-time speed and keeps track of how much the user has heard.

## Events the benchmark reads

| Event | Fields used |
| --- | --- |
| `input_audio_buffer.speech_started`, `.speech_stopped` | `item_id`, `audio_start_ms` or `audio_end_ms` |
| `response.created` | `response.id` |
| `response.output_item.added` | `item.id`, `item.type` |
| `response.output_audio.delta`, `response.output_audio.done` | `response_id`, `item_id`, `delta` |
| `response.output_audio_transcript.delta` | `item_id`, `delta` |
| `response.output_item.done` | Messages: `id`, `status`, `content[].transcript`. Function calls: `id`, `status` (`completed`), `call_id`, `name`, `arguments` as JSON text |
| `response.done` | `response.id`, `status`, `status_details`, `usage`, `output[].id` |
| `conversation.item.truncated` | `item_id`, `audio_end_ms` |
| `error` | `error.type`, `code`, `message`, `param`, `event_id` |

Other events are ignored. Scoring needs the speech events and the transcripts: without `speech_started` and `speech_stopped` the benchmark cannot time the user's turns.

## When the user interrupts

On `speech_started` the benchmark stops playing the response and tells the server what the user heard:

- For the item that was playing: `conversation.item.truncate` with `content_index` 0 and `audio_end_ms` set to the milliseconds played.
- For every item that had not started playing: `conversation.item.delete`.

Audio of the cancelled response that arrives afterwards is discarded.

## Tool calls

A completed `function_call` item is executed, one call at a time. The result comes back as `conversation.item.create` with a `function_call_output` item that carries the `call_id` and the result as text. After the results the benchmark sends `response.create`, unless a response is active, a call is open or the user is speaking.

A result usually contains the new page text. Only the newest page text stays in the conversation, so the benchmark removes the older one:

1. It deletes the first page item (`dcx_page0`) with `conversation.item.delete`.
2. It deletes the previous result that carried a page text and creates it again in the same place, with a one-line note in place of the page text: `conversation.item.create` with `previous_item_id` set to the function-call item.

This is why client-assigned item IDs, `previous_item_id` and deletion are required.

When a trial ends while a response is active, the benchmark sends `response.cancel` and waits up to 3 s for that response's `response.done`.

## Errors

| The server sends | The benchmark |
| --- | --- |
| HTTP 401 or 403 at the handshake; an `error` of type or code `insufficient_quota`, `invalid_api_key`, `authentication_error` or `permission_error` | Stops the run |
| HTTP 429; an `error` of type or code `server_error`, `api_error`, `session_expired`, or one that contains `rate_limit` | Discards the attempt and [tries the item again](running.md#attempts) |
| Any other `error` | Records it and goes on. Three failed responses in a row end the trial |

`usage` in `response.done` is recorded when present. It is not required.

## Check your server

```bash
uv run duplexcua doctor --model model.yaml
```

The check opens a session, offers one tool and closes; it exercises the connection and the setup above. It does not send audio or call a tool. Run one item to test the rest.
