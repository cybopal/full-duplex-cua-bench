# Connect your model

The **system under test** is what you evaluate. The benchmark talks to it through a **protocol**: the code that turns the simulated user's audio into requests to your server, and your server's answers into speech and tool calls. You describe your system in a small file, the **model profile**.

```bash
uv run duplexcua doctor --model model.yaml                      # checks the file, the key and one session
uv run duplexcua run --model model.yaml --tasks quickstart
```

Every system gets the same input: the user's speech as audio, the page as accessibility-tree text, 14 browser tools and `finish_task`. Agents act on single page elements. There are no application-specific shortcuts. Screenshot observations are not part of this release.

## Three access types

| Access type | Protocols | You provide |
| --- | --- | --- |
| [Realtime speech interface](#realtime-speech-interface) | `openai_realtime` and the vendor protocols below | One endpoint that takes audio and returns audio and tool calls |
| [Cascade](#cascade) | `cascade` | A chat server with tool calling, a speech recognizer, a speech synthesizer |
| [Audio-input LLM](#audio-input-llm) | `omni` | A chat server that accepts audio, a speech synthesizer, a speech recognizer for diagnostics |

`uv run duplexcua doctor --protocols` lists the protocols of your installation. Each has an example profile, `configs/examples/<protocol>.yaml`, and a page that says what a server must implement.

### Realtime speech interface

One connection takes the user's audio, returns the model's audio and carries tool calls. The model or its server decides when to speak and when to yield.

If you serve your own model, implement the OpenAI Realtime wire format as described in [`openai_realtime`](protocols/openai_realtime.md) and use that protocol. The other protocols speak the formats of particular services, or of servers compatible with them:

| Protocol | Service | Default key variable |
| --- | --- | --- |
| [`openai_realtime`](protocols/openai_realtime.md) | Any server with the OpenAI Realtime format; without `endpoint`, the official one | `DUPLEXCUA_MODEL_API_KEY`; without `endpoint`, `OPENAI_API_KEY` |
| [`delegating_realtime`](protocols/delegating_realtime.md) | A realtime session whose voice model hands the work to a second, planning model | `OPENAI_API_KEY` |
| [`gemini_live`](protocols/gemini_live.md) | Gemini Live | `GEMINI_API_KEY` |
| [`grok`](protocols/grok.md) | Grok Voice | `XAI_API_KEY` |
| [`qwen_realtime`, `qwen_live`](protocols/qwen.md) | Qwen-Omni Realtime, Qwen-Audio Live | `DASHSCOPE_API_KEY` |
| [`seeduplex`](protocols/seeduplex.md) | Seeduplex | `SEED_SPEECH_API_KEY` |
| [`nemotron`](protocols/nemotron.md) | Self-hosted voice-chat servers of the Nemotron family | `DUPLEXCUA_MODEL_API_KEY` |

Delegation is a property of one protocol, not an access type of its own: the planner is reached through the same session.

### Cascade

You provide three services: an OpenAI-compatible chat server with tool calling, a speech recognizer and a speech synthesizer. The benchmark supplies the reference agent that connects them. It detects speech, decides when a user turn has ended, keeps the conversation, cancels a reply when the user interrupts, and synthesizes sentence by sentence.

The recognizer and synthesizer speak a [small HTTP interface](protocols/cascade.md#speech-servers) with four routes. If your services have another interface, put a thin wrapper in front of them. This release does not contain a server for it.

Install the [local speech detector](quickstart.md#2-install) for `cascade` and `omni` with `uv sync --python 3.12 --extra cascade`.

### Audio-input LLM

The chat model hears the user: each user turn is added to the conversation as audio. Everything else is the cascade's reference agent. The recognizer is still called, but its transcripts are only recorded; they never reach the model. See [`omni`](protocols/omni.md).

## Reference agents, and what their scores mean

`cascade` and `omni` are **reference agents provided by the benchmark**. Their score describes your model *and* the reference agent *and* the speech services, as one system. Keep that in mind in two situations:

- **Comparing two models.** Use the same protocol, the same speech services and the same settings for both. Then the difference can be put down to the model.
- **Comparing cascade with audio input.** A difference between the two cannot be attributed to a single component, because several change at once. In the paper, Cascade used Qwen3-ASR-1.7B, Qwen3.8-27B and Qwen3-TTS-12Hz-1.7B-Base. Its Omni system used Qwen3-Omni-30B-A3B-Instruct with the same synthesizer. The two differ in the language model, its size and the way speech reaches it.

In a report, name all parts: the chat model, the recognizer, the synthesizer and the protocol.

## The model profile

YAML or JSON. One flat mapping, the same shape for every protocol:

```yaml
name: my-model                    # optional: the label reports use (default: the model id)
protocol: openai_realtime         # required
model: your-model-id              # required
endpoint: wss://host/v1/realtime  # where the model is served, when the protocol needs it
api_key_env: MY_MODEL_API_KEY     # NAME of the environment variable that holds the API key
auth_header: Authorization        # optional: the header that carries the key (this is the usual default)
auth_format: "Bearer {key}"       # optional: its value, with {key} where the key goes
headers:                          # optional: further request headers
  X-Project: demo
output_voice: default             # any further field is an option of the protocol
```

- Every field except `name` and `item_cost_cap_usd` is checked by the protocol. An unknown field is an error, and the message names the fields the protocol accepts.
- `api_key_env` is the name of a variable, never the key. The key is read when a session starts and is not written to any file of a run. Without the field, the protocol reads its default variable; `duplexcua doctor` says which.
- `headers` are stored with the run, in `plan.json`. Do not put secrets there.
- There is no list of approved models or hosts. What the benchmark cannot know, for example the price of a model, is reported as unknown. One exception: `openai_realtime` *without* an `endpoint` accepts only models whose price is built in.
- `item_cost_cap_usd` is accepted only by `openai_realtime` without an `endpoint`, the one case with known prices. It changes what is scored: see [limits](running.md#limits-and-the-ledger). Limits for a whole run are options of `duplexcua run`, not fields of the profile.
- The example profiles do not run as they are. A profile that still points at a `*.example` host is refused.

Options by protocol:

| Protocol | Options |
| --- | --- |
| `openai_realtime` | `endpoint`, `output_voice` |
| `cascade` | `endpoint` (required), `asr_url` (required), `tts_url` (default: `asr_url`), `auth` (`bearer` sends the key to the chat server, `none` sends no key), `enable_thinking` |
| `omni` | those of `cascade`, and `audio_format`: `audio_url` (default) or `input_audio` |
| `qwen_realtime`, `qwen_live` | `host` (a workspace host name) or `endpoint` (a compatible server), `output_voice`, `page`; `qwen_live` also `delegation` |
| `grok`, `gemini_live` | `endpoint`, `output_voice`, `page` |
| `seeduplex` | `endpoint`, `output_voice` |
| `delegating_realtime` | `planner` (required: the model that does the work), `endpoint`, `output_voice`, `transcript_split_rule`, `transcript_gap_s`, `voice_gap_s`, `voice_peak_min` |
| `nemotron` | `endpoint` (required) |

`api_key_env`, `auth_header`, `auth_format` and `headers` work with every protocol that sends a key.

## Check before you run

```bash
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

The model check opens one session, offers one harmless tool and closes the session. It sends no audio, no page and no task text. Your provider may still bill the connection. `--no-probe` checks the file and the key variable only.

## What is sent to your model

The model receives the user's speech, instructions, the tool list and the text of the pages the agent visits. Use a hosted provider only if it protects these inputs, limits processing to the trial, prohibits training and independent reuse, and deletes the inputs when processing ends. See the [dataset license summary](data.md#license-in-plain-words).

## Your protocol is not in the list

Write an adapter: one class that implements the agent session interface. [Extending](extending.md#add-a-protocol) shows how. Before you do, check whether a small proxy in front of your server can offer the OpenAI Realtime format; that needs no change to the benchmark.

Version 1.1.1 supports agents that use the benchmark's tools. It does not expose a network interface for agents that control the computer through their own tools.
