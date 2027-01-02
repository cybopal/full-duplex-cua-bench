# Connect your agent

The **agent** is what you evaluate. It may be a single realtime model, or a system: a model with its own planner, or a text model combined with the benchmark's reference agent and your speech services. The benchmark talks to it through a **protocol**: the code that turns the simulated user's audio into requests to your server, and your server's answers into speech and tool calls. You describe the agent in a small file, the **model profile**, and pass it with `--model`.

## What can be evaluated

Every agent gets the same input: the user's speech as audio, the page as accessibility-tree text, 14 browser tools and `finish_task`. Agents act on single page elements. There are no application-specific shortcuts.

An agent can be evaluated if it

- takes streaming audio and replies with audio,
- reads pages as text, and
- performs every computer action through the benchmark's tools.

Your own planner or sub-agents may run behind that interface. See [an agent with its own planner](#an-agent-with-its-own-planner).

Version 1.1.1 does not support agents that need screenshots, agents that control the computer through their own tools, or products that can only be reached through their own interface. Scoring reads the benchmark's tool calls to decide when an agent responded, stopped or adjusted, so own-tool agents need more than a network interface. See the [roadmap](roadmap.md).

## Choose a protocol

| You have | Protocol | What you need to do | Suites |
| --- | --- | --- | --- |
| A hosted realtime API | The provider's, from the [table below](#realtime-protocols) | Set the model ID and the key | Web, macOS |
| Your own speech model or agent | `openai_realtime` | Serve it in the [OpenAI Realtime format](realtime_server.md) | Web, macOS |
| A text model with tool calling | [`cascade`](#cascade-and-audio-input-models) | Write a [speech server](protocols/cascade.md#speech-servers) for recognition and synthesis | Web |
| An audio-input model with tool calling | [`omni`](#cascade-and-audio-input-models) | Write the same speech server | Web |

`uv run duplexcua doctor --protocols` lists the protocols of your installation. Each has a template, `configs/examples/<protocol>.yaml`, whose comments name the fields to set.

### Realtime protocols

One connection takes the user's audio, returns the agent's audio and carries tool calls. The model or its server decides when to speak and when to yield.

| Protocol | Service | Default key variable | Suites |
| --- | --- | --- | --- |
| [`openai_realtime`](realtime_server.md) | Any server with the OpenAI Realtime format; without `endpoint`, the official one | `DUPLEXCUA_MODEL_API_KEY`; without `endpoint`, `OPENAI_API_KEY` | Web, macOS |
| `delegating_realtime` | GPT-Live: a realtime session whose voice model hands the work to a second, planning model | `OPENAI_API_KEY` | Web, macOS |
| `gemini_live` | Gemini Live | `GEMINI_API_KEY` | Web, macOS |
| `grok` | Grok Voice | `XAI_API_KEY` | Web, macOS |
| `qwen_realtime`, `qwen_live` | Qwen-Omni Realtime, Qwen-Audio Live | `DASHSCOPE_API_KEY` | Web, macOS |
| `seeduplex` | Seeduplex | `SEED_SPEECH_API_KEY` | Web, macOS |
| `nemotron` | Self-hosted voice-chat servers of the Nemotron family | `DUPLEXCUA_MODEL_API_KEY` | Web |

Delegation is a property of one protocol, not an access type of its own: the planner is reached through the same session.

To use OpenAI's own service with `openai_realtime`, set `endpoint` to `wss://api.openai.com/v1/realtime`, `model` to the model's ID and `api_key_env` to the variable with your OpenAI key. This works for any of OpenAI's realtime models. The cost of a trial is then unknown to the benchmark, so the [cost cap per item](running.md#limits-and-the-ledger) does not apply.

For `gpt-realtime-2.1`, the model of the paper, the price is built in: leave out `endpoint` and `output_voice`, and the cost is tracked and the cap applies as in the paper's runs. Other model IDs are refused without an `endpoint`.

A compatible `openai_realtime` server always needs a key variable. If your server checks no key, export any non-empty value.

## Write the model profile

Copy the template of your protocol and edit it:

```bash
cp configs/examples/openai_realtime.yaml model.yaml
```

The profile is YAML or JSON. It is one flat mapping with the same shape for every protocol:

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
output_voice: marin               # any further field is an option of the protocol
```

- Every field except `name` and `item_cost_cap_usd` is checked by the protocol. An unknown field is an error, and the message names the fields the protocol accepts.
- `api_key_env` is the name of a variable, never the key. The profile is copied into every run directory (`plan.json`), and run directories get shared; a key in the profile would travel with them. `doctor` and `run` refuse a profile whose `api_key_env` looks like a key. The key itself is read from the variable when a session starts and is not written to any file of a run. Without the field, the protocol reads its default variable; `duplexcua doctor` says which.
- `headers` are stored with the run, in `plan.json`. Do not put secrets there.
- There is no list of approved models or hosts. What the benchmark cannot know, for example the price of a model, is reported as unknown.
- `item_cost_cap_usd` is accepted only by `openai_realtime` without an `endpoint`, the one case with known prices. It changes what is scored: see [limits](running.md#limits-and-the-ledger). Limits for a whole run are options of `duplexcua run`, not fields of the profile.
- The templates do not run as they are. A profile that still points at a `*.example` host is refused.

## Before you use a hosted provider

The agent receives the user's speech, instructions, the tool list and the text of the pages it visits. Use a hosted provider only if it protects these inputs, limits processing to the trial, prohibits training and independent reuse, and deletes the inputs when processing ends. See the [dataset license summary](data.md#license-in-plain-words).

## Check the connection

```bash
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

The check opens one session, offers one harmless tool and closes the session. It sends no audio, no page and no task text. Your provider may still bill the connection. `--no-probe` checks the file and the key variable only.

`doctor` prints one line per check, and a `FAIL` line says what to do:

```text
FAIL     model endpoint  the server refused the credentials (authentication, permission or quota)
                         -> Check the endpoint, the model id and the key in the profile; ...
```

If the check fails, its message says how far it got: no connection at all (address, network or proxy), an HTTP status from the server (address, model ID or key), or refused credentials (key, permission, balance or spending limit).

The message is written by `doctor` and does not repeat what the server answered, because that text may name your account. `--verbose` adds the server's answer, on one line, at most 2000 characters, with the key masked:

- A server that refused the connection request with an HTTP status: the body of its answer, after `the server said:`.
- A server that accepted the connection and then sent an error, which is how a rejected key often arrives: the error, after `details:`.

```text
FAIL     model endpoint  the endpoint answered the connection request with HTTP 400 (address, model id or key); the server said: {"error":{"message":"The model your-model-id is not available."}}
```

To read the body of an HTTP refusal, `doctor` sends the connection request a second time. A server may send no body; `gemini_live`, `cascade` and `omni` do not use this connection path.

`run` always records the server's answer, in the progress line and in `failure.json`: a run directory is yours to keep or to share, and the server's own words are what explains a refusal.

A passing check shows that the session can be set up. It does not exercise a tool call. For `cascade` and `omni` it asks the speech server for its description and the chat server for its model list; it sends no chat request and no audio. Run one item to test the whole path.

## Gemini Live: context and cost

The Gemini Live protocol has no message that deletes or replaces an earlier turn, so every tool result, with its page state, stays in the context. With `openai_realtime` and `grok` only the newest page state is kept. In long trials the context reaches the model's limit; the service then drops the oldest content without a notice, and the user's first spoken request can be among it. macOS trials are the more exposed, because their page states are larger. The benchmark does not work around it: the behaviour is the service's own, and the published results include it.

The growth also sets the cost. Every model turn is billed for the whole context it reads, and a trial has tens of turns, so one trial can use several million input tokens although it lasts two minutes. In five macOS trials run for this version, a trial used between one and eight million input tokens. Run a few items and read your provider's usage before you start a full suite.

## Through an API relay

A relay (an API gateway that resells access to several providers under one key) works when it passes the provider's realtime WebSocket through unchanged. Use the provider's protocol, point `endpoint` at the relay and name the variable that holds the relay's key:

```yaml
# OpenAI Realtime through a relay
name: relay-gpt-realtime
protocol: openai_realtime
model: gpt-realtime-2.1
endpoint: wss://relay.example/v1/realtime
api_key_env: RELAY_API_KEY
output_voice: marin
```

```yaml
# Gemini Live through a relay that keeps Google's path
name: relay-gemini-live
protocol: gemini_live
model: gemini-4-live
endpoint: wss://relay.example/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent
api_key_env: RELAY_API_KEY
```

Three things differ between relays, and their documentation is the place to look:

- **Whether the realtime interface is relayed at all.** Many relays offer a provider's text models but not its realtime voice interface, and a model that appears in a relay's list can still be unavailable. `doctor --model` tells you in a few seconds.
- **How the key is sent.** The default is `Authorization: Bearer` for `openai_realtime` and the bare key in `x-goog-api-key` for `gemini_live`. Change it with `auth_header` and `auth_format`.
- **Whether the relay wants the model outside the protocol.** `endpoint` takes no query string. A relay that reads the model from a request header can be given one with `headers`. Do not put secrets there: the profile is stored with the run.

A relay is a further party that sees the trial's inputs. [The conditions for a hosted provider](#before-you-use-a-hosted-provider) apply to it too. Name the relay with your results: it can change limits, timeouts and the handling of long sessions.

The judge can use a relay in the same way, because it only needs OpenAI-compatible chat completions: set `endpoint` to the relay's base address, for example `https://relay.example/v1`.

## Behind a proxy

Connections to the model follow the proxy setting of the host: the `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` environment variables, and without them the system proxy of macOS or Windows. So do the dataset download and the judge. Loopback addresses are never proxied, so a model server on the same host is reached directly.

The proxy must be an HTTP proxy. If the setting names a SOCKS proxy, the connection is refused with a message that says so; export `HTTPS_PROXY` with the proxy's `http://` address. A SOCKS address in `ALL_PROXY` has the same effect on the dataset download: `hf auth login` and `fetch` stop with `Using SOCKS proxy, but the 'socksio' package is not installed`. Unset `ALL_PROXY` and export `HTTPS_PROXY`. This applies to the realtime protocols. The speech and chat servers of `cascade` and `omni` are reached directly.

## Cascade and audio-input models

For `cascade` you provide three services: an OpenAI-compatible chat server with tool calling, a speech recognizer and a speech synthesizer. The benchmark supplies the reference agent that connects them. It detects speech, decides when a user turn has ended, keeps the conversation, cancels a reply when the user interrupts, and synthesizes sentence by sentence.

The recognizer and synthesizer speak a [small HTTP interface](protocols/cascade.md#speech-servers) with four routes. A key for a hosted speech service is not enough: put a thin wrapper with these routes in front of your services. This release does not contain such a server.

With `omni` the chat model hears the user: each user turn is added to the conversation as audio. Everything else is the cascade's reference agent. The recognizer is still called, but its transcripts are only recorded; they never reach the model. See [`omni`](protocols/omni.md).

Install the local speech detector for both with `uv sync --python 3.12 --extra cascade`. The detector package pulls in PyTorch, which takes several gigabytes on Linux, although only its ONNX model file is used. To save the space, run these two commands after the base installation instead:

```bash
uv pip install onnxruntime
uv pip install --no-deps silero-vad
```

### What their scores mean

`cascade` and `omni` are **reference agents provided by the benchmark**. Their score describes your model *and* the reference agent *and* the speech services, as one system. Keep that in mind in two situations:

- **Comparing two models.** Use the same protocol, the same speech services and the same settings for both. Then the difference can be put down to the model.
- **Comparing cascade with audio input.** A difference between the two cannot be attributed to a single component, because several change at once. In the paper, Cascade used Qwen3-ASR-1.7B, Qwen3.8-27B and Qwen3-TTS-12Hz-1.7B-Base. Its Omni system used Qwen3-Omni-30B-A3B-Instruct with the same synthesizer. The two differ in the language model, its size and the way speech reaches it.

In a report, name all parts: the chat model, the recognizer, the synthesizer and the protocol.

## An agent with its own planner

Put a server in front of your agent that speaks a supported protocol, usually the [OpenAI Realtime format](realtime_server.md). The benchmark then sees one realtime session, and what happens behind it is yours. Three things to know:

- **Every computer action must be a benchmark tool call.** The agent may plan in its own terms, but each click, entry or navigation has to be issued as one of the supplied tools. The trial ends when the agent calls `finish_task` or the runner ends it.
- **Do not go quiet after a finished response.** If a response ends without a tool call and the agent then stays silent for 3 seconds, the simulated user speaks a [reminder](concepts.md#reminders). That costs autonomy, and the third such turn in a row ends the trial. Keep the response open while the planner works, or end it with a tool call.
- **Say what you changed.** The benchmark sends its instructions at the start of the session, but it cannot see whether your server passes them on. The report does not record a replaced or extended prompt. When you report results, describe the planner and the models, and state whether the benchmark's instructions were used unchanged. A result with changed instructions is a separate condition and should not be placed beside the paper's table without that note.

## Options by protocol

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

Leave out `page` and the options of `delegating_realtime` after `output_voice` to evaluate as in the paper. `page` moves the first page text between a user message and the instructions; the others tune how the front model's transcript is split into turns.

## Your protocol is not in the list

First check whether a small proxy in front of your server can offer the OpenAI Realtime format; that needs no change to the benchmark. Otherwise write an adapter: one class that implements the agent session interface. [Extending](extending.md#add-a-protocol) shows how.
