<div align="center">

# DuplexCUA-Bench

**Benchmarking Full-Duplex Voice Agents for Computer Use by [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** items · **29** apps · **14** interaction types

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Code License Apache-2.0](https://img.shields.io/badge/Code-Apache--2.0-2d6a4f?style=for-the-badge)](LICENSE)
[![Data License Evaluation Only](https://img.shields.io/badge/Data-Evaluation%20Only-7253a0?style=for-the-badge)](#data-and-license)

**[Project Page](https://lab.cybopal.com/full-duplex-cua-bench)** · **[Paper](https://arxiv.org/pdf/2612.32416)** · **[Documentation](docs/index.md)** · **[简体中文](README.zh-CN.md)**

</div>

DuplexCUA-Bench tests what a voice agent does when the user speaks while it is operating a computer. A user might change their mind, tell the agent to stop, or turn to talk to someone else. The benchmark records speech and GUI actions on one timeline, measures when the agent responds, and checks whether the final application state matches what the user wanted.

<p align="center">
  <a href="docs/overview.pdf"><img src="docs/overview.svg" width="100%" alt="Six interaction groups illustrated with one playlist task, five sample Web interfaces from a benchmark covering 29 applications, an English Web performance comparison, and a timeline of an agent undoing a copy."></a>
  <br>
  <em>Overview (Figure 1 in the paper)</em> · <a href="docs/overview.pdf">View figure</a>
</p>

**One task, two ways to test it.** Each task has a control item and variants that change how or when the user speaks. In Figure 1, the user asks the agent to copy a song from one playlist to another, then delete the original playlist.

| Item | What the user does | What is checked |
| --- | --- | --- |
| `control` | Lets the agent finish without interrupting | The agent copies the song, then deletes the original playlist |
| `undo` | After the copy, asks the agent to keep the original playlist and remove the copy | The agent copies the song, then removes the copy. Both playlists keep their original track order |

The 421 Web items each have an English and a Mandarin Chinese version. With 274 English macOS items, that gives 421 × 2 + 274 = 1,116 items. [Concepts](docs/concepts.md#item-types) lists the 14 item types.

## Results

On the English Web suite, GPT-Realtime 2.1 and GPT-Live 1.1 (Astra) had similar task success rates (45.6% and 46.6%), but their action adjustment scores differed sharply (57.2% and 16.1%).

| System | Task success | Action adjustment | Responsiveness (median) | Selectivity | Autonomy |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gemini 4 Live | 51.8% | 58.9% | 77.5% (5.61 s) | 10/19 | 141/218 |
| Qwen3.8-Omni-Flash-Realtime | 47.3% | 50.6% | 63.7% (6.26 s) | 0/19 | 169/199 |
| GPT-Live 1.1 (Astra) | 46.6% | 16.1% | 27.5% (20.38 s) | 18/22 | 135/196 |
| GPT-Realtime 2.1 | 45.6% | 57.2% | 81.4% (9.40 s) | 1/20 | 175/192 |
| Cascade (Qwen3.8-27B) | 44.9% | 60.0% | 77.5% (13.43 s) | 3/18 | 187/189 |
| Grok Voice 3.0 | 43.5% | 53.3% | 84.3% (5.12 s) | 2/16 | 172/183 |
| GPT-Live 1.1 (Luna) | 37.1% | 4.4% | 8.8% (16.91 s) | 11/18 | 145/156 |
| Seeduplex | 27.8% | 25.6% | 55.9% (3.92 s) | 3/13 | 100/117 |
| Omni (Qwen3-Omni-30B) | 12.8% | 7.2% | 27.5% (1.92 s) | 4/7 | 49/54 |

These results come from [Table 4 of the paper](https://arxiv.org/pdf/2612.32416#page=9). Each system ran 421 items with human recordings and GPT-6.1-Terra as judge. [More results](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results) cover Mandarin Chinese, macOS and synthetic speech.

- **Task success** measures the share of assigned items the agent completed correctly.
- **Action adjustment** averages the success rates for six kinds of change (stop, correction, append, undo, switch and insert).
- **Responsiveness** measures how often the agent issued a relevant tool call when a new action was required. The median covers precisely timed responses, from the end of the request to the first such call.
- **Selectivity** measures how often the agent still succeeded when the user spoke to someone else, counting only tasks where the agent passed the matching control.
- **Autonomy** measures the share of successful items completed without help from a reminder.

[Scoring](docs/scoring.md) has the exact rules. Before comparing your numbers with this table, read [the FAQ](docs/faq.md#can-i-compare-my-numbers-with-the-paper).

## Quickstart

This example runs ten Web items using the OpenAI Realtime protocol. You need a Linux amd64 host with Docker ([requirements](#suites-and-requirements)), Git and [uv](https://docs.astral.sh/uv/getting-started/installation/).

**1. Install.**

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
```

**2. Get the dataset and the applications.** First accept the terms on the [dataset page](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench).

```bash
uv run hf auth login
uv run duplexcua fetch
uv run duplexcua env pull web
```

**3. Configure your model.** Set the endpoint, model ID and voice in the profile, then export the API key.

```bash
cp configs/examples/openai_realtime.yaml model.yaml
$EDITOR model.yaml
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

`doctor` checks your setup and opens one test session with the model, which may incur charges. It ends with `This host is ready.` or tells you what to fix.

**4. Run and read the report.** Allow about 20 minutes. Your model provider may charge for these sessions.

```bash
uv run duplexcua run --model model.yaml --tasks quickstart
uv run duplexcua report
```

The report should show `SUBSET: 10 of 421`. If it lists pending judge questions, [score the saved run with a judge](docs/quickstart.md#7-score-with-a-judge). Use these ten items to check your setup. To compare systems, run the [full suite](docs/quickstart.md#run-a-full-suite) with `--tasks all`.

## Evaluate your own system

Your system must use the benchmark's tools. The Web suite supports all three options below. Check [macOS protocol support](docs/environments/macos.md#running-a-scored-trial) before running on a Mac.

| Your system | You provide | Start from |
| --- | --- | --- |
| **Realtime speech model** that exchanges audio and tool calls over one connection | A WebSocket endpoint, a model ID, an API key | [`openai_realtime.yaml`](configs/examples/openai_realtime.yaml) |
| **Text model with tool calling** (cascade) | An OpenAI-compatible chat server, a speech recognizer, a speech synthesizer | [`cascade.yaml`](configs/examples/cascade.yaml) |
| **Audio-input model** that answers in text with tool calls | An OpenAI-compatible chat server that accepts audio, a speech synthesizer and a speech recognizer for diagnostics | [`omni.yaml`](configs/examples/omni.yaml) |

For `cascade` and `omni`, [install the speech detector](docs/quickstart.md#2-install) with `uv sync --python 3.12 --extra cascade`. The benchmark supplies a reference agent that manages turn-taking and interruptions. The score covers the model, reference agent and speech services together. See [supported protocols](docs/models.md).

## Suites and requirements

| Suite | Items | Host | Free disk | Status in 1.1.1 |
| --- | --- | --- | --- | --- |
| **Web** | 15 apps, 421 items per language (English and Mandarin Chinese) | Linux amd64, Docker Engine 28+, Docker Compose 2.24.4+ | About 45 GB | Supports human recordings and synthetic speech |
| **macOS** | 14 apps, 274 English items | Dedicated Apple silicon Mac, macOS 26, APFS, Lume 0.9.0 | At least 80 GiB free after the 22.89 GB download | Runs and scores [items supported by your setup](docs/environments/macos.md#running-a-scored-trial) |

The benchmark itself requires no GPU. Agents receive accessibility-tree text. Screenshot input and [evaluation through a product’s own interface](docs/roadmap.md) are outside this release.

The benchmark apps use known passwords. Run them on a dedicated host, or one shared only with trusted users.

## Documentation

| I want to | Read |
| --- | --- |
| Run a full suite, resume, run in parallel | [Quickstart walk-through](docs/quickstart.md) |
| Understand what a trial does | [Concepts](docs/concepts.md) |
| Connect a model or add a protocol | [Your model](docs/models.md), [Extending](docs/extending.md) |
| Understand the metrics and the judge | [Scoring](docs/scoring.md) |
| Look up commands, limits and the run directory | [Running](docs/running.md) |
| Run on macOS | [macOS environment](docs/environments/macos.md) |
| Check comparability, cost and data rules | [FAQ](docs/faq.md), [Data](docs/data.md) |

## Data and license

The code is licensed under [Apache-2.0](LICENSE). The dataset is licensed separately for evaluation only. Training and redistribution are prohibited. See [data terms](docs/data.md) and [license scope](LICENSE_SCOPE.md).

Keep task texts, transcripts and recordings out of public issues. [Contributing](CONTRIBUTING.md) explains how to report a problem without them. For questions about the data, write to [lab@cybopal.com](mailto:lab@cybopal.com).

## Citation

```bibtex
@misc{pan_duplexcua_bench,
  title         = {{DuplexCUA-Bench}: Benchmarking Full-Duplex Voice Agents for Computer Use},
  author        = {Pan, Jingduo and Yang, Kaidi and Wang, Junfang and Song, Xinxin and
                   Shi, Yinan and Wang, Xiangyu and Jueluo, Yawei and Cheng, Yuxiao and Yang, Zhao},
  year          = {2026},
  eprint        = {2612.32416},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  url           = {https://arxiv.org/abs/2612.32416}
}
```

When you report a result, state the code version, the dataset revision and the judge model.

We thank our colleagues for recording the English and Mandarin scripts and the CyboPal team for feedback on the tasks and evaluation tools.
