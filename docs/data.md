# Data

The task definitions, expected values and recordings are distributed separately in the dataset [`cybopal/full-duplex-cua-bench`](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench) on Hugging Face, under its own license.

## Get it

1. Open the dataset page, read the license and accept the terms with your Hugging Face account.
2. Run `uv run hf auth login` on the host or set `HF_TOKEN`. A fine-grained token needs the permission "Read access to contents of all public gated repos you can access"; without it the download is refused with HTTP 403.
3. Choose one download command from the repository root.

```bash
uv run duplexcua fetch                        # pinned dataset revision
uv run duplexcua fetch --revision REV         # a tag or commit, for results you want to repeat
uv run duplexcua fetch --suite web            # without the macOS items and speech, about 0.4 GB less
uv run duplexcua fetch --suite macos          # the macOS items and speech only, about 0.4 GB
```

The files go to `DUPLEXCUA_DATA`, by default `~/.cache/duplexcua/data`. Set the variable, or pass `--data DIR`, to use another place. The dataset is about 1.2 GB.

`fetch` checks the files listed in `SHA256SUMS` for the requested suites. A Hub download records the repository, revision and resolved commit. Every run copies that record. If verification fails, repeat the download with the same options. The default revision is pinned to the code release. Use `--revision main` to request the latest dataset explicitly.

Updating a directory leaves unlisted files in place. Review any warning about leftover audio. If you receive a valid withdrawal notice, stop using the affected recordings immediately and follow the [license](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/blob/main/LICENSE) instructions for deleting copies and derivatives, including older downloads and caches, and confirming compliance within 30 days of receipt.

On a host without access to Hugging Face, copy a complete dataset directory there and run `uv run duplexcua fetch --from DIR`. Links in that directory are followed, so the result holds real files. Record the original revision separately because a local import records the source directory. Each user needs authorized access and must accept the terms.

## Layout

```text
LICENSE                         the evaluation license, version 1.1
README.md, SCHEMA.md            the dataset card; every file and field
SHA256SUMS                      checksums of dataset files
tasks/web/en.jsonl, zh.jsonl    Web items, one per line
tasks/web/subsets.json          named subsets, for example quickstart
tasks/web/scoring/              per-item scoring parameters
tasks/macos/en.jsonl            macOS items
tasks/macos/base_tasks.json     macOS tasks: setup, what to collect, checks
tasks/macos/scoring/            per-item scoring parameters
env/web/                        facts about the seeded applications that triggers and checks need
env/macos/plans.json            setup plans for all 91 macOS base tasks
env/macos/files/                116 files referenced by those plans, named by SHA-256
audio/<suite>/human/<voice>/       recordings
audio/<suite>/synthetic/<voice>/   synthesized speech
manifests/<suite>/              which voice speaks which item; clip index; timing annotations
results/                        aggregate results of the paper
```

You do not need to know this layout to run the benchmark. `uv run duplexcua tasks list` and `uv run duplexcua tasks show ITEM` read the items for you.

### An item

| Field | Meaning |
| --- | --- |
| `item_id`, `task_id` | The item, and the task it is a variant of. All variants of a task share its `task_id` |
| `app`, `type`, `language` | Application, [item type](concepts.md#item-types), `en` or `zh` |
| `opening` | What the user says first, in segments, with scripted pauses |
| `events` | The interjection, if any: its text and the condition that triggers it |
| `expect` | What must be true at the end: the check and its parameters, and forbidden actions |
| `fallback_reply`, `fallback_replies` | Reminder lines |
| `timeout_s` | Time limit, when it differs from the default (macOS) or always (Web) |
| `start_url`, `user_voice` | Web only: start page, synthetic voice |
| `macos` | macOS only: platform-specific part |

English and Chinese Web items share the same IDs. Use the item ID to identify a task in code, reports and issues. For public issues and pull requests in this repository, follow the [contribution guidelines](../CONTRIBUTING.md#do-not-post-benchmark-content) and omit task content.

**Keep the item files private.** Give the agent only the inputs the benchmark sends it.

### Voices

| | Web | macOS |
| --- | --- | --- |
| English, human | 16 speakers | the same 16 |
| Chinese, human | 6 speakers | |
| Synthetic | 6 voices per language | the 6 English voices |

Competing background voices are synthetic on both tracks. All clips are 16 kHz mono WAV. The voice of an item is fixed, so every system hears the same clip.

All 22 speakers volunteered and consented to research use and public release of their recordings.

## License in plain words

This is a summary of the CyboPal Benchmark Evaluation License, version 1.1. The [dataset license](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/blob/main/LICENSE) governs use.

**You may**
- evaluate models and agents for research and internal evaluation of commercial products.
- send a hosted model or judge only the inputs needed for a trial. The provider must protect those inputs, prohibit training and independent reuse, and delete the inputs when processing ends.
- publish scores, item IDs, per-item metrics, methods and de-identified analyses. Credit CyboPal Lab and DuplexCUA-Bench, link to the dataset, identify the revision and describe changes that affect comparability.
- quote a limited number of task texts, transcripts, screenshots or trajectory excerpts in papers, reports, talks and issue reports when needed to explain a result or defect. Attribute them to DuplexCUA-Bench and keep them to the minimum needed for the explanation. Do not publish speaker recordings.

**You may not**
- train, fine-tune or distill any model on the data, or on anything derived from it. This includes both voice tracks, transcripts and traces.
- redistribute, mirror or sell the data, including as part of a container or package.
- identify speakers, make voiceprints or clone voices.

**Keep run directories private.** They contain task texts, page texts and transcripts.

Downloading the dataset at run time with your own account, as `uv run duplexcua fetch` does, is not redistribution. Everybody who works with the data needs access of their own.

For permissions, corrections or a withdrawal, write to [lab@cybopal.com](mailto:lab@cybopal.com). Do not attach recordings.

## Why the data is not in the repository

Separate distribution reduces the risk of test items entering training corpora. It also lets users obtain the recordings under the evaluation license while reusing the code under [Apache-2.0](../LICENSE).
