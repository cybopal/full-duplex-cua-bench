# The macOS environment

Run supported English items on a dedicated Mac. Each trial starts from a fresh Lume clone. The benchmark collects the application state before discarding the clone, so you can score the run again later.

## What the suite is

274 English items across 14 native applications, built from 91 tasks: Finder, TextEdit, Notes, Reminders, Contacts, Clock, Stickies, Music, Preview, Visual Studio Code, Obsidian, and LibreOffice Writer, Calc and Impress. The 14 item types are the same as on the Web. The [counts](../concepts.md#item-types) are on the concepts page. There is no Chinese macOS suite.

In the paper's macOS experiments, the agent read the accessibility tree of a virtual machine and acted on elements by index.

## Dataset and scoring

| Part | State |
| --- | --- |
| Items, tasks, check parameters, both voice tracks | In the dataset: `tasks/macos/`, `audio/macos/`, `manifests/macos/` |
| Setup plans | `env/macos/` contains the plans and files needed to prepare the initial state. Coverage depends on the dataset revision |
| Scoring | `uv run duplexcua score RUN_DIR` accepts an existing macOS run directory with traces and collected state |
| [Trace format](../trace.md) and [final state](../running.md#final_statejson) | Defined, including the parts only macOS uses |
| Results of the paper | In the dataset: `results/` |

[Install the benchmark](../../README.md#quickstart) and accept the terms on the [dataset page](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench). From the repository root, sign in, fetch the data and list the macOS items.

```bash
uv run hf auth login
uv run duplexcua fetch
uv run duplexcua tasks list --suite macos
```

## Preparing a seed

Download `lume-0.9.0-darwin-arm64.pkg.tar.gz` from the [Lume 0.9.0 release](https://github.com/trycua/cua/releases/tag/lume-v0.9.0). Extract the archive, open the installer package and follow its prompts. Check that `lume --version` prints `0.9.0`.

Use a dedicated Apple silicon Mac running macOS 26 or later with Lume 0.9.0 and APFS. Leave at least 80 GiB
free after downloading the 22.89 GB [Lume archive](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume).
The 80 GiB check applies to the initial import. Keep room for disposable clones and trial output during evaluation.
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

To upgrade a seed created by `env up macos`, pass its previous `deployment.json` as the seed config. The installer verifies the recorded service digest before updating a private clone. Keep the original deployment record and its SSH files. If the previous service cannot be verified, prepare a fresh seed from the archive.

## Checking the environment

```bash
uv run duplexcua doctor --suite macos
```

Check that the host, deployment, guest and dataset are ready. The `runtime` line shows how many items have supported setups. A coverage warning means that you can run a subset. A failure needs attention before you start. The macOS dataset has no `quickstart` subset. If you omit `--model` or `--judge`, the corresponding endpoint checks are skipped.

The deployment check verifies the seed and the installed service digest. The guest check boots a disposable clone,
reads an accessibility snapshot and deliberately opens Terminal inside the clone to verify launch detection
and termination. It then disposes of the clone.

## Running a scored trial

The macOS runtime accepts `openai_realtime`, `qwen_realtime`, `grok`, `qwen_live`, `delegating_realtime`, `seeduplex` and `gemini_live`. It does not yet run `cascade`, `omni` and `nemotron`: the runtime has no playback and delivery rules for the way these three delimit speech ([what a protocol must declare](../extending.md#one-adapter-two-platforms)). The paper reports macOS results for Cascade and Omni, obtained with the original implementation. Running both on macOS with this runtime is [planned](../roadmap.md#planned). Use one trial at a time on the Mac.

List the supported items before choosing one. Configure a [model profile](../models.md) and set its API key. The example uses a Qwen Realtime profile saved as `model.yaml` and one English Stickies item with recorded speech. Running the trial connects to your model and can incur charges.

```bash
uv run duplexcua tasks list --suite macos --tasks supported
uv run duplexcua run --suite macos --model model.yaml --tasks CTL-ST-01 --out runs/mac-check
uv run duplexcua report runs/mac-check
```

Use `--voice synthetic` for the synthetic track. To run every supported item, use `--tasks supported` with a new output directory. The CLI checks the selection before starting any trials. If an explicit list or `--tasks all` includes an unsupported item, the command identifies the problem and stops. Report the selected IDs, dataset revision, voice track and item count with your results. Subset scores cannot be compared directly with whole-suite scores.

**Time.** A trial ends at the latest after 600 s. Cloning the virtual machine before it and collecting the state after it add about a minute. In the trials run for this version, most ended within two to five minutes; `stop` items often run to the limit, because the agent is expected to stay idle.

**Repeated attempts.** A guard inside the virtual machine watches the application during the trial. If its record has a gap, for example because macOS failed to answer an accessibility read, the attempt is invalid: the progress line says `attempt 1 of 3 gave no result (final collection: ...), trying again`, and the item is tried again, up to [three attempts](../running.md#attempts). The model session of the invalid attempt has been used and may be billed.

If a spoken answer needs a judge, [configure a judge](../scoring.md#the-judge) and run `uv run duplexcua score runs/mac-check --judge judge.yaml`. To continue an interrupted batch, repeat the original run command with `--resume` and the same output directory.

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
| Time limit | 180 s by default, up to 360 s for some items | 600 s |
| Final checks | On the live application, at the end of the trial | During scoring, from the collected state |
| Start page given to the model | Yes | No. The agent has to look first |

These differences are part of how the paper evaluated the two platforms. Results of the two suites should be reported separately.
