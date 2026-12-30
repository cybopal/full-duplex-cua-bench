# Extending

Choose an extension based on the interface you need to change.

| You want to add | How | Effort |
| --- | --- | --- |
| A model that speaks a supported protocol | A model profile. No code | minutes |
| A new model protocol | One class, one registry line | the main extension point |
| A final-state check | A function, referenced by item data | small, but you also need items |
| A trigger, reminder or termination rule | Change the runner | possible, not pluggable |
| A platform | An environment, a profile, an environment service, item data, a suite scorer | a project |

Make extensions in a checkout. Run the following commands from the repository root to install the project in editable mode and run the tests.

```bash
uv sync --python 3.12 --extra cascade --extra test
uv run pytest tests
```

The tests use invented tasks and scripted servers. They need no dataset, no Docker and no model.

## Add a protocol

The interfaces are in one package, `duplexcua.api`. It imports nothing from the rest of `duplexcua`, documents every type, and is the surface that stays stable. For an agent it is `duplexcua/api/agent.py`. One `AgentSession` handles one trial:

| Method | Purpose |
| --- | --- |
| `start(config)` | Connect, configure tools and instructions, place the start observation. Returns when the session can take audio |
| `send_audio(frame)` | One frame of user audio, of exactly the size the session declared. Called in real time, silence included |
| `events()` | An async iterator of what the model does: speech, transcripts, tool calls, response boundaries, detected user speech |
| `tool_result(result, observation)` | Return the result of a tool call |
| `request_response()` | Ask the model to continue, for protocols that need to be asked |
| `interrupt(heard)` | The user has started to speak; says how much of each reply was actually played |
| `cancel_response()` | Stop the response in progress |
| `close()` | Close and return the usage |

**What an adapter does not do.** It has no clock of its own, plays no audio, sends no reminder, never ends a trial and runs no tool. All that belongs to the runner and is the same for every model. This is what keeps results comparable.

Subclass `BaseSession` (`duplexcua/agents/base.py`). It has defaults for the optional methods, so the smallest useful adapter implements five: `start`, `send_audio`, `events`, `tool_result` and `close`.

```python
from duplexcua.agents.base import BaseSession
from duplexcua.api import AudioFormat, SessionInfo

PROTOCOL = "my_protocol"

class MySession(BaseSession):
    info = SessionInfo(
        protocol=PROTOCOL,
        audio_in=AudioFormat(sample_rate=16000, frame_ms=20),
        audio_out_rate=24000,
        turn_detection="server",       # who reports that the user speaks
        interruption="local",          # playback stops; the session need not do anything
        continuation="auto",           # the model goes on by itself after a tool result
        observation_edit="none",       # older page texts cannot be shortened
    )

    def __init__(self, profile, *, frame_log=None, playback_probe=None):
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        self.profile = profile

    async def start(self, config): ...
    async def send_audio(self, frame): ...
    async def events(self): ...            # an async generator of AgentEvent objects
    async def tool_result(self, result, observation=None): ...
    async def close(self): ...

def validate_profile(profile):
    """Raise ValueError when the model profile does not fit this protocol."""

def create(profile, *, frame_log=None, playback_probe=None):
    return MySession(profile, frame_log=frame_log, playback_probe=playback_probe)
```

Then:

1. Put the module next to the other adapters and add it to the `_BUILTIN` table in `duplexcua/agents/registry.py`. The table needs the three names above: `PROTOCOL`, `create`, `validate_profile`.
2. Add `configs/examples/my_protocol.yaml`. A test loads the example of every registered protocol.
3. Add `docs/protocols/my_protocol.md`: what a server must send and accept.
4. Test against a scripted server. `tests/runtime/` has one such test per protocol.
5. Check the connection with `uv run duplexcua doctor --model my_model.yaml`, then try a few items.

### One adapter, two platforms

You write the adapter once. Neither platform names a protocol: each reads what the adapter declares in `SessionInfo` and chooses how to play the model's speech and how to confirm that the model heard the user.

| `SessionInfo` field | It says | Used for |
| --- | --- | --- |
| `output_items`, `output_end` | How the model's audio is delimited: items with ids closed one by one, one piece per turn, or a continuous stream | Simulated playback |
| `turn_detection` | Who reports that the user speaks: the server, the input transcript, or the adapter | Confirming delivery (macOS), barge-in |
| `input_timing` | For `turn_detection="transcript"`: the clock of the transcript positions | Confirming delivery (macOS) |
| `interruption` | Who cuts the model's speech when the user barges in | Barge-in |

The Web suite has a playback rule for every combination the built-in adapters use. The macOS suite queues the user's speech and waits for proof that the model received it, so it supports fewer:

| On macOS | Supported | Not yet |
| --- | --- | --- |
| `output_items` / `output_end` | `server` / `item_done`; `stream` / either end; `per_response` / `exhaustion` or `response_done` | `per_response` / `item_done`; `chunks` |
| `turn_detection` | `server`; `transcript` with `input_timing` | `client` |

An adapter outside these combinations still runs on Web. On macOS, `doctor --suite macos` and `run` stop before connecting and name the missing rule. Adding the rule is a change to the runner (`duplexcua/runner/link.py`, `duplexcua/runner/output/`), not to the adapter.

If your protocol gives no ids to audio items or no final transcript, do not invent them in the adapter. Declare the shape (`output_items="per_response"`, for example) and the runner numbers the pieces and collects the text.

Points that decide whether results are right:

- **Report what the model has heard.** `SpeechStarted`, `SpeechStopped` and `InputTranscript` tell the benchmark when user speech reached the model. Scoring uses this.
- **Classify errors.** Raise `SessionError` with the right `kind`. `infra` and `rate_limit` mean that the trial says nothing about the model and can be repeated. `quota` stops the run. An outcome of the model itself, such as a refusal, is not a `SessionError`; it belongs in `ResponseDone.error` or `ProviderError.error`.
- **Pass tool arguments on as the model wrote them.** The benchmark parses them.
- **Declare deviations.** `SessionInfo.policy` lists how trial rules may vary for a protocol. Leave the defaults unless your protocol cannot do what they assume.
- **Never write credentials** to events or errors. Return them from `secrets()` as well, so that they are removed from stored files.

## Add a check

**Web.** A check is a function `check_<name>(params)` in `duplexcua/envs/web/checks/<app>.py`. It reads the live application and returns `{"passed": bool, "details": ["PASS ...", "FAIL ..."]}`. Values that belong to one item come in as parameters from the item's `expect` block. They do not go into the code.

**macOS.** A check is a pure function of the collected state, registered by name:

```python
@register("files.preserved")
def files_preserved(state, params, reply):
    yield check("files_preserved", ...)
```

It lives in `duplexcua/scoring/checks/`. The module must be listed in `FUNCTION_MODULES` in `registry.py` of that package. The task names the function and its parameters.

## Change a trigger, reminder or termination rule

The rules are separate classes in `duplexcua/simulator/`, and their numbers are in the platform profile. But the runner creates the Web rules directly: there is no setting that selects another one. To use a different rule you change `duplexcua/runner/trial.py`.

Results obtained with changed rules or numbers are results of another benchmark. Do not report them as DuplexCUA-Bench results.

## Add a platform

Use the Web suite as the reference for end-to-end execution. For an example of seed preparation and guest checks, see `duplexcua/envs/macos/` and `env-images/macos/`. A new platform can reuse the model adapters, trace format and metrics. The following components handle platform-specific behavior.

1. **The environment.** Implement `Environment` from `duplexcua/api/environment.py`: reset, tools, execute, observe, sample state, collect the final state.
2. **The platform profile.** One `PlatformProfile` (`duplexcua/api/profile.py`) with the numbers of the trial protocol, plus the prompts.
3. **The environment service.** A service inside the image that restores the application's state. Give its interface a version, and refuse an image whose version does not match, as [`ENV_API.md`](../env-images/web/ENV_API.md) does for the Web.
4. **The suite runtime.** What the batch driver needs: the environment of an item and which items may not run together. The model is `WebRuntime` in `duplexcua/envs/web/suite.py`.
5. **Trigger, reminder and termination rules**, when the Web rules do not fit. See above.
6. **A suite scorer** in `duplexcua/scoring/suites/`, and item data in the [dataset layout](data.md#layout).
7. **The command line** selects the suite, checks that the requested items can run and starts the appropriate runtime.

A runtime of your own is possible, too. Scoring needs a run directory with `plan.json`, valid [traces](trace.md) and final states, and item data. It does not care what wrote them.

Please [open an issue](../CONTRIBUTING.md) to discuss the interfaces before adding a platform.
