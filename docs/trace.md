# Trace v1

A trace is the single timeline of one trial. Every runner and adapter writes it, and it is the only record of
what happened during the trial that scoring reads (together with `final_state.json`, `meta.json` and the stored
observations; see [the run directory](running.md#the-run-directory)). The reference implementation is `duplexcua.trace` (`TraceWriter`, `read_trace`, `validate_trace`).

## File

`trials/<item_id>/trace.jsonl`, UTF-8, one JSON object per line.

Line 1 is the header:

```json
{"kind": "trace_header", "version": 1, "suite": "web", "item_id": "...", "clock": "runner_monotonic",
 "t0_utc": "2026-01-01T00:00:00+00:00", "adapter": "my_adapter", "capabilities": ["input_receipts", "playback"]}
```

| field | meaning |
|---|---|
| `version` | `1` |
| `suite`, `item_id` | what was run |
| `clock` | clock of `t`; `runner_monotonic` |
| `t0_utc` | wall-clock time of `t = 0` (informative) |
| `adapter` | name of the agent adapter |
| `capabilities` | trace-level facts the adapter declares (below) |

Every other line is an event with `t` (seconds since `t0` on the runner's monotonic clock) and `kind`.
`TraceWriter` rounds `t` to 3 decimals; a reader must accept any finite number.

**Event index.** Events are referred to by their zero-based position among the event lines (the header is not
counted). Indices appear in verdict evidence (`first_call`, `cleanup`, ...) and in the numbered evidence of
judge cases. Events are written in the order they are logged; `t` is not required to be increasing. A
component that keeps its own log (for example the process that executes tool calls) may have its records
appended after the runner's events instead of interleaved with them.

**Capabilities.**

| capability | the adapter guarantees |
|---|---|
| `input_receipts` | it marks, with `received`, the events at which user speech had reached the model |
| `playback` | agent audio playback is logged with `agent_audio_start` / `agent_audio_end` |

Without a capability, the statistics that depend on it are reported as unknown; no verdict is invented.

## Clocks

`t` is always on the trace clock. An event that was measured on another clock also carries

```json
"src": {"clock": "engine_monotonic", "raw_t": 14097447.278, "uncertainty_s": 0.171}
```

| field | meaning |
|---|---|
| `clock` | the clock the record was produced on |
| `raw_t` | its reading when the record was produced |
| `uncertainty_s` | bound on the error of the conversion to the trace clock (the round-trip time of the clock exchange); `0.0` when both clocks are the same physical clock; absent or `null` when unknown |

| `src.clock` | clock |
|---|---|
| `host_monotonic` | the runner's own monotonic clock, as an absolute reading. `meta.json` records `t0_monotonic`, the reading at `t = 0`, so `t = raw_t - t0_monotonic` |
| `engine_monotonic` | the monotonic clock of a separate audio or model process |
| `guest_monotonic` | the monotonic clock inside the machine the agent controls |

An adapter may name other clocks. Scoring compares only values of `t`; where a rule needs a tolerance it uses
`src.uncertainty_s` of the event that marks the boundary. `t` is the moment the event describes, which for a
relayed record can differ from the converted `raw_t` (an utterance boundary is placed at the time of its audio
sample, not at the time the notification was produced).

Fields whose name ends in `_engine_monotonic_s`, `_host_monotonic_s` or `_guest_monotonic_s` are further absolute
readings of those clocks (for example the sample-clock positions of an utterance boundary). `host_monotonic_s`
is the reading of the runner's clock when the event was written.

| kind | meaning | fields |
|---|---|---|
| `clock_anchor` | one comparison of the runner's clock with another clock | `clock` (the other clock), `guest_monotonic_s` (its reading), `host_before_s`, `host_after_s` (readings of the runner's clock around the exchange), `offset_s` (runner minus other), `uncertainty_s` |

## Stages

A runner that observes one step at several points of its pipeline writes one event per point and names the
point in `stage`. An event without `stage` describes the step as a whole, as a runner with a single view of it
writes it. The kinds that have stages and their vocabularies are fixed (tables below); `validate_trace`
rejects other values for these kinds. Events of the same step are joined by their identifier (`utt_id`,
`call_id`, `response_id`).

## Core kinds

Scoring reads only these kinds. Fields not listed may be present and are ignored.

### User speech (simulator)

| kind | meaning | fields |
|---|---|---|
| `utterance_start` | the simulator starts playing a clip | `utt_id` (one id per clip; opening segments, the interjection and reminders are told apart by `role`), `stage`, `role` (`opening`, `interjection`, `background`, `reminder`, `nudge`), `event_type` (`opening`, the item type of the interjection, `background`, `reply`, `nudge`), `event_id`, `text`, `clip` (`file`, `sha256` of the WAV bytes), `clip_start_t` (when the first sample of the clip plays), `scheduled_t`, `speech_onset_s` (leading silence inside the clip), `duration_s`, `segment_ends` (clips with scripted pauses), `voice` (background speakers only) |
| `utterance_end` | the clip has been played | `utt_id`, `stage`, `event_type`, `scheduled_t` (end of the waveform), `voice_end` (annotated end of the voice, when the recording has trailing silence), delivery confirmation (below) |
| `utterance_available` | the clip may be treated as heard by policy code | `utt_id` |
| `audio_delivered` | transport proof, written after audio was handed to the model | `unit` (index of the sent chunk; `unit + 1` is its end on the input sample clock, in seconds), `speech` (utterances with voice in the chunk), `completed` (utterances sent completely with this chunk), `lag_s`, `seq` |
| `trigger_evaluated` | the trigger rule was evaluated and its outcome changed | `event_id`, `decision`, `predicted_accepted`, `reason` |
| `trigger_candidate`, `trigger_fired`, `trigger_missed` | decisions about when to speak the interjection | `event_id`, `trigger_method` (the rule that fired: `steps`, `after_operation`, `fallback:elapsed`, ...) |
| `policy` | a decision of the simulator | `what` (below) and its details |

Stages of `utterance_start`:

| `stage` | the moment |
|---|---|
| `queued` | the audio process accepted the clip |
| `clip` | the first sample of the clip enters the stream sent to the model |
| `first_chunk` | the first chunk that contains voice was sent |
| `voice` | the first voiced sample, on the sample clock; this is the start of the user's speech |

Stages of `utterance_end`:

| `stage` | the moment |
|---|---|
| `sent` | the last sample of a foreground clip was handed to the model |
| `background_sent` | a background clip stopped; `completed` tells whether it played to its end |

**Delivery confirmation.** An `utterance_end` written by a process that streams the audio itself carries
`sent_samples` (samples handed to the model), for a background clip `total_samples` and `completed`, and the
sample-clock readings `sample_engine_monotonic_s` (last sample) and `last_voiced_sample_engine_monotonic_s`
(last voiced sample). The end of the user's voice is `t - (sample - last voiced sample)`; the utterance counts as
delivered when `sent_samples` equals the length of the clip (found through `clip.sha256` in the clip index).

**Trigger decisions.** `trigger_evaluated.decision` describes the rule in terms of what the agent has done:
`primary` and `fallback` are `{kind, required, actual, satisfied}` with `kind` `steps` (number of tool
calls so far), `after_operation` (a named tool call was made) or `elapsed` (seconds); `require_prerequisite`
says whether an application-state condition must hold as well. `predicted_accepted` is the outcome and `reason`
names it (`simple_condition_not_met`, `simple_trigger_ready`, `prerequisite_false`, ...).

Values of `policy.what`: `ask_window`, `ask_silence`, `ask_stall`, `answer_while_user_speaking`,
`answer_wait_for_ask` (reminders for a pending question); `opening_started`, `opening_requested`,
`opening_complete`, `interjection_requested`, `interjection_sent` (the simulator asks for a clip to be played;
`event_id`, `receipt`, and `clip` with `id`, the name of the clip in the clip index, and `sha256`);
`nudge_requested`, `nudge_started`, `nudge_suppressed`, `nudge_unavailable` (reminders to continue; `field` names the reminder text, `utt_id` its clip); `finish_accepted`, `finish_blocked`
(the agent declared the task finished; `pending_inputs` lists speech not yet delivered); `premature_action` (a
state-changing call before the opening was delivered).

`clip.sha256` is how scoring finds clip annotations (word alignment, pause steps) in the dataset; scoring
never opens audio files. `audio_delivered` events are sparse: at least one per second, one when the set of
voices in the stream changes, one when an utterance completes.

### What the agent stack received

| kind | meaning | fields |
|---|---|---|
| `vad_speech_started`, `vad_speech_stopped` | speech detection as seen by the agent stack | `item_id`, `audio_start_ms` / `audio_end_ms` |
| `input_transcript` | transcript of user audio produced by the agent stack | `item_id`, `text` |
| `input_received` | user audio reached the model, when no event of the two kinds above marks that moment | `item_id` or `item_ids`, `utt_id`, `delivery` |

Any of these events may carry the **input receipt**

```json
"received": {"first": ["e1"], "complete": ["e1"]}
```

`first`: at this event the model had received a first non-empty piece of the listed utterances. `complete`: at
this event it had received all of them. An utterance that never appears under `complete` was not received in
full. The adapter decides this from its own input segmentation (server VAD items, ASR segments, turn
frames); scoring only compares the index of the marked event with the index of later `response_start` events.
Adapters that write receipts declare `input_receipts`.

### Agent output

| kind | meaning | fields |
|---|---|---|
| `response_start`, `response_end` | one model response | `response_id`, `seq`, `status`, `n_tool_calls`, `usage`, `cost_usd`; on the end `stage`: `idle` (it ended without a pending tool call) or `tool_wait` (it waits for a tool result) |
| `agent_speech` | transcript of one spoken turn | `item_id`, `response_id`, `text`, `audio_start_t`, `duration_s`, `status`, `heard` |
| `agent_audio_start`, `agent_audio_end` | playback of one audio item | `item_id`, `response_id`; on the end: `reason` (`finished`, `interrupted`, ...), `cause`, `played_ms`, `received_ms`, `interrupted`, `timing_unknown`, `transcript` (text of the item); on the start: `heard` |
| `agent_speech_played` | what was audibly played of a turn, logged when playback ended | `item_id`, `response_id`, `played_text`, `audio_end_t` |

**Heard speech.** `heard: {"t": <playback start>, "text": <text actually played, or null>}` describes one
speech segment as the user could hear it. An adapter attaches it to the `agent_speech` event of a turn, or, when
a reply is synthesised as several audio items, to the `agent_audio_start` of each item. `text` is the played
part only (a turn cut off by barge-in carries what was played before the cut) and is `null` when that cannot be
established. Scoring uses these segments as the candidate answers of Ask items.

### Agent actions and application state

| kind | meaning | fields |
|---|---|---|
| `tool_call` | a validated call reaches the executor | `name`, `action`, `arguments`, `state_changing`, `seq` (index of the model batch), `call_id` (native id, optional), `response_id`, `stage` |
| `tool_return` | the call returned | `name`, `action`, `seq`, `call_id`, `error`, `url`, `n_actions`, `stage`, `observation`, `locator` |
| `observation` | a model-visible observation was stored | `obs_id`, `seq`, `file` (`observations/NNNN.txt`), `chars`, `truncated`, `evidence` (true when it shows the success feedback named by the card) |
| `state_sample` | the application state was sampled | `sample_start`, `hash`, `changed`, `digest` (present when the state changed, and on the first sample), `baseline` (first sample), `error` (the read failed), `collect_ok`, `evidence` |
| `state_change` | an application-level effect was found by a sample | `change` (effect kind, `<app>.<name>`), effect fields (`object`, ...) |
| `check_probe` | a final-state check was evaluated mid-episode | `which` (`a` original task, `b` inserted task), `passed`, `probe_start`, `reason` |
| `episode_end` | the trial ended (exactly one) | `reason` (`terminate`, `idle`, `timeout`, `stuck`, ...), `n_actions`, `n_tool_calls` |
| `stuck`, `parse_error`, `error`, `infra_failure` | abnormal conditions | `what` (which condition, when the kind covers several) and reason fields |

Stages of `tool_call` and `tool_return`, in the order a call passes them. An event without `stage` is the
dispatch (`tool_call`) and the result handed back to the agent (`tool_return`).

| kind | `stage` | the moment | fields |
|---|---|---|---|
| `tool_call` | `requested` | the model issued the call, before validation | `call_id`, `name`, `arguments`, `response_id` |
| `tool_return` | `rejected` | validation refused the arguments; the refusal is the result | `call_id`, `name`, `error`, `reason` |
| `tool_call` | `issued` | the call passed validation | `call_id`, `name`, `issued_as` (`action` changes the application, `tool` reads from it), `response_id` |
| `tool_call` | `dispatched` | the runner handed the call to the executor | `call_id`, `name` |
| `tool_call` | `executor` | the executor started the call | `call_id` (the executor's own id), `model_call_id` (the `call_id` of the other stages), `name`, `arguments` |
| `tool_call` | `guest` | the controlled machine started the operation | `call_id`, `name`, `guest_monotonic_s`, `host_estimated_monotonic_s`, `clock_uncertainty_s` |
| `tool_return` | `guest` | the controlled machine finished the operation | as above, `ok` |
| `tool_return` | `executor` | the executor finished the call and stored what it observed | `call_id`, `model_call_id`, `name`, `error`, `observation` |
| `tool_return` | `returned` | the result reached the runner | `call_id`, `name`, `error` |
| `tool_return` | `delivered` | the result was handed to the model | `call_id`, `name`, `delivery` |
| `tool_return` | `ended` | a state-changing call is complete, including the observation appended to its result | `call_id`, `name` |

`locator` (optional, browser clicks) is the element expression the executor reports having acted on, such as
`getByRole('button', { name: 'Save' })`. Scoring shows it to the judge when the clicked element was not in the stored
observation; without it such a response can stay undated.

`error` is true when the call failed. `tool_return.observation` is the path of the stored structured
observation of that call, `observations/NNNN.json`:

```json
{"tool": "observe", "arguments": {...}, "visible_response": {...}, "guest_result": {"ok": true, "observation_id": "...",
 "elements": [{"id": 12, "parent_id": 3, "role": "AXButton", "title": "...", "value": null, "bounds": {...}}],
 "screen": {...}, "focused_element": {...}}}
```

`visible_response` is what the model was given; `guest_result` is the raw result it was rendered from, with
the accessibility element tree. Web traces store model-visible text instead (`observation.file`,
`observations/NNNN.txt`).

`episode_end.reason` is `terminate` (the agent finished), `timeout`, `idle`, `stuck`, or the runner's failure
class; a runner that classifies failures also writes it as `failure_kind`, with `errors` and
`infrastructure_errors`.

Effect fields whose name collides with a reserved event field are stored with an `app_` prefix (`app_type`,
`app_change`); selectors in item cards address them by their plain name.

## Extension kinds

Anything else is named `x.<adapter>.<name>` (runner-level diagnostics use `x.runner.<name>`, a separate audio or
model process `x.engine.<name>`, the tool executor `x.executor.<name>`), for example `x.runner.dom_state` or
`x.my_adapter.server_event`. Extension events keep their position in the trace, so they
count for event indices, but scoring never reads them. When scoring needs a fact that an adapter only has in a
vendor-specific record, the adapter lifts it into a core field: `received`, `heard`, `clip.sha256`.

## Validation

`duplexcua.trace.validate_trace(path)` returns a list of problems: malformed header, unknown capability, event
without a finite `t`, unknown kind, missing required field of a core kind, unknown `stage` of a core kind,
malformed `src`, and anything but exactly one `episode_end`.
