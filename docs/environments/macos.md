# The macOS environment

Version 1.0.0 lets you list items, score recorded trials, prepare a Lume seed and [check the environment](#checking-the-environment). **New scored macOS runs are unavailable.**

## What the suite is

274 English items across 14 native applications, built from 91 tasks: Finder, TextEdit, Notes, Reminders, Contacts, Clock, Stickies, Music, Preview, Visual Studio Code, Obsidian, and LibreOffice Writer, Calc and Impress. The 14 item types are the same as on the Web. The [counts](../concepts.md#item-types) are on the concepts page. There is no Chinese macOS suite.

In the paper's macOS experiments, the agent read the accessibility tree of a virtual machine and acted on elements by index.

## What is released

| Part | State |
| --- | --- |
| Items, tasks, check parameters, both voice tracks | In the dataset: `tasks/macos/`, `audio/macos/`, `manifests/macos/` |
| Setup plans | `env/macos/` in the dataset contains plans for 57 of the 91 base tasks and 62 files used by those plans |
| Scoring | `uv run duplexcua score RUN_DIR` accepts an existing macOS run directory with traces and collected state |
| [Trace format](../trace.md) and [final state](../running.md#final_statejson) | Defined, including the parts only macOS uses |
| Results of the paper | In the dataset: `results/` |

[Install the benchmark](../quickstart.md#2-install) and accept the terms on the [dataset page](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench). From the repository root, sign in, fetch the data and list the macOS items.

```bash
uv run hf auth login
uv run duplexcua fetch
uv run duplexcua tasks list --suite macos
```

## Preparing a seed

Use a dedicated Apple silicon Mac running macOS 26 with Lume 0.9.0 and APFS. Leave at least 80 GiB
free after downloading the 22.89 GB [Lume archive](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume).
The guest runs macOS Sequoia 15.6.1. Keep the imported image, deployment record and SSH identities private.

```bash
uv run duplexcua env pull macos
uv run duplexcua env up macos
```

By default, the CLI downloads the [Lume revision pinned in the code](../../duplexcua/envs/macos/image.py)
and checks the archive size and SHA-256. To reuse a local archive, run `uv run duplexcua env pull macos --from DIR`
instead of the first command. The directory must contain exactly one `.aar` file.
The importer verifies the archive again, extracts a new seed, provisions fresh SSH identities and
installs the versioned service on the offline copy. A failed import can leave staging files under
`~/.duplexcua-lume/`. Check that the volume is detached before cleaning up a failed import.

If you already have a compatible, stopped seed with a provisioned guest SSH key, skip the download.
Run `uv run duplexcua env up macos --seed-config PATH` instead of the two commands above. Provide a private JSON object with four string fields.
`seed` is the Lume name under `~/.lume`, `identity` is the local path to the private key, `known_hosts`
is the path to the guest host-key pin and `host_alias` is the alias in that file. This path installs
the service on a new clone. It uses the existing key and leaves the input seed stopped and unmodified.
The service requires no listening port or SSH forwarding.

## Checking the environment

```bash
uv run duplexcua doctor --suite macos
```

**In 1.0.0, this command reports `FAIL` for `runtime` and exits with code 1 even when setup succeeds.**
This reflects the restriction on new scored macOS runs. Check the individual results before deciding whether to repeat setup.

- **Seed and dataset ready.** Look for `ok` on `python`, `host`, `deployment`, `guest` and `dataset`. The only `FAIL` should be `runtime`. Investigate any other failure or missing check.
- **Expected warnings.** The macOS dataset has no `quickstart` subset. Without `--model` and `--judge`, the command also warns that it skipped those endpoint checks.

The deployment check verifies the seed and the installed service digest. The guest check boots a disposable clone,
reads an accessibility snapshot and deliberately opens Terminal inside the clone to verify launch detection
and termination. It then disposes of the clone.

## Disposable clones

Before cloning, the host records a random trial name under a locked slot in
`~/.duplexcua-slots/`. After cloning, it records the disk identity. The next use of that slot
retries failed cleanup. The macOS doctor also checks all idle slots before its guest probe.
Active slots, unregistered VMs and disks whose identity cannot be verified are never removed.
If the host shut down during cloning and no disk identity was recorded, inspect the named VM manually.

## Web and macOS in the paper

| | Web | macOS |
| --- | --- | --- |
| World | Shared applications in containers, reset before each trial | One disposable virtual machine per trial |
| Interjections depend on | Page and application state | Steps and operations of the agent |
| Reminders | After 3 s of quiet, spoken 1 s later. A third idle turn ends the trial | After 4 s of inactivity, at most two. None after a stop or undo request |
| Final checks | On the live application, at the end of the trial | During scoring, from the collected state |
| Start page given to the model | Yes | No. The agent has to look first |

These differences are part of how the paper evaluated the two platforms. Results of the two suites should be reported separately.
