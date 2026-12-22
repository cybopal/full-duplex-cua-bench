# Omni protocol

The Omni session (`duplexcua.agents.reference.omni`) is the [cascade](cascade.md) with one difference: the chat model
hears the user. Each user turn is appended to the conversation as audio instead of a transcript. Everything
else on that page applies unchanged: the speech servers, the common rules, the chat request, tools, observation
folding, placeholders, interruption and synthesis.

## Model profile

```json
{"protocol": "omni", "model": "my-audio-model", "endpoint": "http://llm.example:8000/v1",
 "asr_url": "http://speech.example:8100"}
```

The fields of the cascade profile, plus:

| field | meaning | default |
|---|---|---|
| `audio_format` | how a user turn is put into a chat message: `audio_url` or `input_audio` | `audio_url` |
| `enable_thinking` | as on the cascade | `null` (not sent) |

## User turns in the chat request

At the end of every turn, also one in which nothing intelligible was said, the turn's audio (the span the
cascade would send to `/asr`) becomes one `user` message with one content part. The audio is a WAV file,
16 kHz mono PCM16.

`audio_format: "audio_url"`:

```json
{"role": "user", "content": [{"type": "audio_url", "audio_url": {"url": "data:audio/wav;base64,UklGR..."}}]}
```

`audio_format: "input_audio"`:

```json
{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": "UklGR...", "format": "wav"}}]}
```

Every request carries every audio part so far, so the server must accept as many audio parts per request as the
longest trial has user turns (a limit of 64 has been enough). A request over that limit is an HTTP 400 that is
not a context-length error and ends the trial without a result.

`chat_template_kwargs` is not sent unless the profile sets `enable_thinking`.

## Reply cleaning

Some servers leave chat-format tokens in a reply when tools are in use. `<|im_start|>` with an optional role
and every other `<|...|>` token are removed from the reply before it is spoken or kept in the conversation.

## The recogniser is a diagnostic

`POST /asr` is still called for every turn, after the turn is in the conversation and the response has been
requested. Its transcript is recorded (`input_transcript` with `diagnostic: true`) and never reaches the
model. A failed diagnostic request is recorded and does not fail the trial. `GET /info` must still answer.
Audio never appears in a trace or an error text: data URLs and long base64 runs are replaced by
`<audio redacted>`.
