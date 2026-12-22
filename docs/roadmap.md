# Roadmap

## Future directions

- Run and score the 274 English macOS items end to end.
- Connect agents that use their own computer tools through a network version of the [agent session interface](extending.md#add-a-protocol).
- Evaluate finished products through their own interfaces using the recording protocol from Section 5 of the paper.
- Check saved Web application state offline. In 1.0.0, final-state checks run once against the live application.

## Known gaps

- **Parallel trials.** A run executes one trial at a time. To run independent applications in parallel, [start several runs and merge them](quickstart.md#run-several-trials-at-the-same-time).
- **Memory.** Allow an estimated 11 GB for a full Web deployment and one trial. Actual requirements depend on the applications you start.
- **Date-sensitive content.** Shop vouchers expire after 2027-12-31, and the month in which a trial runs affects navigation in the Nextcloud calendar. See [Web limitations](environments/web.md#known-limitations) for the affected items.

## Reproducibility

By default, `uv run duplexcua fetch` and `uv run duplexcua env pull web` download the current `main` revision of their respective repositories. Use `--revision` with a commit ID to repeat a download. The [macOS archive](environments/macos.md#preparing-a-seed) defaults to a specific revision pinned in the CLI.

## Protocol coverage

Testing for 1.0.0 included live services for `qwen_realtime`, `cascade` and `omni`. For the other protocols, validation compared recorded or scripted sessions with the implementation used for the paper. To test your provider's current endpoint, run `uv run duplexcua doctor --model model.yaml`. The test opens a session and may incur charges. Please [report compatibility issues](../CONTRIBUTING.md#report-a-problem).
