# macOS environment service

Version 1.0.0 supports [Lume seed preparation and environment checks](../../docs/environments/macos.md). New scored macOS runs are unavailable.

The guest service exposes accessibility tools and supports setup and state collection in a single workspace
for Finder, Preview, Obsidian and Visual Studio Code. Notes, Reminders and TextEdit have setup workers and native state readers.
Clock, Contacts and Stickies accept application-specific actions and collect native state.
For these applications, `gui` receives an ordered list of named operations and positional arguments.
Setup and state collection are limited to the applications listed above. The service does not support paired tasks.

The service validates the application and restricts file imports to the trial workspace.
The readers use an independent accessibility client in an isolated interpreter. Their UI operations
do not change the model's observation identifiers or tool history. The service has no listening socket. Each
isolated trial starts one copy of the installed program over a pinned SSH connection. The application guard
monitors denied apps while the tool channel is active. A separate process records application launches,
execution evidence and code entry panels.

The CLI builds and installs the service during `uv run duplexcua env up macos`. To build the service separately, run
`uv run python env-images/macos/build.py /tmp/service.pyz` from the repository root. The builder prints the archive SHA-256.
The service uses the host's catalog, validation and accessibility renderer to match its page size calculation. Install the archive read-only at
`/opt/duplexcua/service.pyz` in an isolated image with the guest interpreter and PyObjC permissions.
Never put SSH identities, recordings, task payloads or answers in the archive.

## API 1.0

Requests and small replies use single UTF-8 JSON lines up to 16 MiB. For larger replies the service
first sends a JSON header with `api`, `seq`, `bytes` and `sha256`, followed by that number of UTF-8
bytes and one newline. The host checks length, digest and sequence before accepting the result.
Replies are limited to 256 MiB. Requests carry `api`, `seq`, `method` and
`params`. Responses echo the version and sequence and contain `result` or a service `error`. A failed
channel ends the trial. Tool errors are ordinary results with `ok=false` and can be shown to the agent.

- `hello` reports versions, build digest, guest OS, interpreter, PyObjC, accessibility and eslogger permissions, catalog and observation format.
- `clock` returns the guest monotonic clock.
- `session.open` requires profile `ax`, `allow_commands=false` and extra denied bundle identifiers in `deny`.
- `tool.call` takes a call ID, name and validated arguments. The host handles speech and completion.
- `health` and `events` return monitor status and the guest event log from an optional offset.
- `quiesce` stops the monitor and prevents further tool calls. Closing stdin ends the process.
- `setup` accepts an application and its setup and collection parameters. `collect` reads initial state
  before the application audit and final state after sealing it. `collect.extra` reads a separate
  collection configuration only after sealing.
- `audit.start` settles the desktop, enables accessibility flags and starts an independent process.
  The process observes application launches and code entry panels and subscribes to exec, fork and
  exit events through the guest's existing eslogger grant. It keeps a projection without command
  arguments or environment variables. A missing or stale heartbeat leaves an incomplete audit.
- `seal` follows `quiesce`. It stops the audit and checks continuity, recorder shutdown and violations.
  The host retains earlier gaps even after recovery. Only the scorer determines attribution.
- `audit.check` runs a launch and termination probe in a dedicated disposable clone before setup.
  Never run it on a scored trial. The probe closes the session to further tool calls.
