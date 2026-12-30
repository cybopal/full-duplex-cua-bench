# Roadmap

## Planned

- **Cascade and Omni on macOS.** The paper reports macOS results for both. The public runtime runs them on Web only, so those macOS results cannot yet be reproduced with it.
- **Nemotron on macOS.** `nemotron` runs on Web only.
- **Proxy support for the speech and chat servers** of `cascade` and `omni`. Only the realtime protocols [follow the host's proxy setting](models.md#behind-a-proxy).

## Future directions

- Evaluate agents that use their own computer tools. This needs a way for the agent to report its actions and changes to the scoring rules that read tool calls, in addition to a network version of the [agent session interface](extending.md#add-a-protocol).
- Evaluate finished products through their own interfaces using the recording protocol from Section 5 of the paper.
- Check saved Web application state offline. Web final-state checks run once against the live application.

## Known gaps

- **Parallel trials.** A run executes one trial at a time. To run independent applications in parallel, [start several runs and merge them](running.md#run-several-trials-at-the-same-time).
- **Memory.** Allow an estimated 11 GB for a full Web deployment and one trial. Actual requirements depend on the applications you start.
- **Date-sensitive content.** Shop vouchers expire after 2027-12-31, and the month in which a trial runs affects navigation in the Nextcloud calendar. See [Web limitations](environments/web.md#known-limitations) for the affected items.

## Reproducibility

The CLI pins the official dataset (`fd28e42`), Web package (`7d26986`) and [macOS archive](environments/macos.md#preparing-a-seed) (`7942d34`) to specific commits. Use `--revision main` for the latest revision or supply a full commit ID. The macOS archive must also match the expected checksum.

Use `uv sync --locked` to reproduce the dependencies. A run plan includes the package version and, when running from a Git checkout, its commit and whether the code has local changes. It records the Web package commit for Hub downloads and the SHA-256 of each Compose file. Keep any local changes separately. For local imports, record the original source revision yourself.

## Protocol coverage

Testing for 1.0.0 included live services for `qwen_realtime`, `cascade` and `omni`. For the other protocols, validation compared recorded or scripted sessions with the implementation used for the paper. To test your provider's current endpoint, run `uv run duplexcua doctor --model model.yaml`. The test opens a session and may incur charges. Please [report compatibility issues](../CONTRIBUTING.md#report-a-problem).
