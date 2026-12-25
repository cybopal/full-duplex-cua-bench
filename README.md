<div align="center">

# DuplexCUA-Bench

**Benchmarking Full-Duplex Voice Agents for Computer Use by [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** items · **29** apps · **14** interaction types

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Browser Docker](https://img.shields.io/badge/Browser-Docker-1964c7?style=for-the-badge&logo=docker&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-browser-docker)
[![macOS Lume](https://img.shields.io/badge/macOS-Lume-183047?style=for-the-badge&logo=apple&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume)

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white)](#requirements)
[![Code License Apache-2.0](https://img.shields.io/badge/Code%20License-Apache--2.0-2d6a4f)](LICENSE)
[![Data License Evaluation Only](https://img.shields.io/badge/Data%20License-Evaluation%20Only-7253a0)](#license)

**[Project Page](https://lab.cybopal.com/full-duplex-cua-bench)** · **[Paper (PDF)](https://arxiv.org/pdf/2612.32416)** · **[Quickstart](#quickstart)** · **[Citation](#citation)**

English | [简体中文](README.zh-CN.md)

</div>

DuplexCUA-Bench tests how voice agents handle interruptions while using a computer. A user might change their mind, ask the agent to stop or start talking to someone else. The benchmark aligns speech with GUI actions to measure when the agent responds and checks whether the final application state matches the user's intent.

The Web suite covers 15 apps with the same 421 items in English and Mandarin Chinese. The macOS dataset covers 274 English items across 14 apps. You can [run and score supported macOS items](docs/environments/macos.md#running-a-scored-trial) on a dedicated Mac.

<p align="center">
  <a href="docs/overview.pdf"><img src="docs/overview.svg" width="100%" alt="Six interaction groups illustrated with one playlist task, five sample Web interfaces from a benchmark covering 29 applications, an English Web performance comparison, and a timeline of an agent undoing a copy."></a>
  <br>
  <em>DuplexCUA-Bench overview (Figure 1 in the paper)</em> · <a href="docs/overview.pdf">View figure</a> · <a href="https://arxiv.org/pdf/2612.32416">Read the paper</a>
</p>

[What you can evaluate](#what-you-can-evaluate) · [Quickstart](#quickstart) · [Reading a result](#reading-a-result) · [Reference results](#reference-results-from-the-paper) · [Requirements](#requirements) · [Scope](#scope-of-this-release) · [Documentation](docs/index.md)

## What you can evaluate

The thing you evaluate is the **system under test**. There are three access types. They differ in the interface your model offers.

| Access type | What you provide | Example profile | Protocol page |
| --- | --- | --- | --- |
| **Realtime speech interface**: audio in, audio out and tool calls on one connection | A WebSocket endpoint, a model id, an API key | [`openai_realtime.yaml`](configs/examples/openai_realtime.yaml) | [`openai_realtime`](docs/protocols/openai_realtime.md) and [the other realtime protocols](docs/models.md#realtime-speech-interface) |
| **Cascade**: a text model with tool calling | An OpenAI-compatible chat server, a speech recognizer, a speech synthesizer | [`cascade.yaml`](configs/examples/cascade.yaml) | [`cascade`](docs/protocols/cascade.md) |
| **Audio-input LLM**: a model that takes audio and answers in text with tool calls | An OpenAI-compatible chat server that accepts audio, a speech synthesizer, a speech recognizer (diagnostics only) | [`omni.yaml`](configs/examples/omni.yaml) | [`omni`](docs/protocols/omni.md) |

For the last two, the benchmark supplies a **reference agent** that handles turn taking, interruption and the conversation around your model. The score then describes your model together with that agent. See [the attribution caveat](docs/models.md#reference-agents-and-what-their-scores-mean).

## Quickstart

You need a Linux amd64 host with Docker and about 45 GB of free disk space ([requirements](#requirements)). Time is mostly download time, plus roughly 20 minutes for the ten trials.

**1. Install.** You need Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). The example uses a realtime model.

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
uv run duplexcua --version
```

For `cascade` or `omni`, use `uv sync --python 3.12 --extra cascade` to install the [local speech detector](docs/quickstart.md#2-install).

**2. Get the dataset and the applications.** Open the [dataset page](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench), accept its terms, and sign in.

```bash
uv run hf auth login
uv run duplexcua fetch               # items and speech, about 1.2 GB
uv run duplexcua env pull web        # container images, about 9 GB
```

**3. Describe your model.** Copy the example that fits, put in your address and model id, and export the key it names.

```bash
cp configs/examples/openai_realtime.yaml model.yaml
$EDITOR model.yaml
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

For the Web suite, `doctor` checks the host, Docker, disk and memory, the dataset, the applications and your profile, and opens one test session with your model. It ends with `0 failure(s) ... This host is ready.` or says what to fix.

**4. Run ten tasks and read the report.** This calls your model and may cost money.

```bash
uv run duplexcua run --model model.yaml --tasks quickstart
uv run duplexcua report
```

`run` starts the applications it needs, runs one trial per item, scores the run and takes the applications down. The report has this shape (the numbers here are placeholders):

```text
DuplexCUA-Bench report for runs/web-my-realtime-model-en-20270101-120000
  suite web, language en, human voice; system my-realtime-model (openai_realtime, model your-model-id)
  10 items planned: 10 with a result, 0 with failed attempts only, 0 not run
  used: 1130 s connected (all attempts)

INCOMPLETE - these are not benchmark results. What can be said so far:
  Task success              40.0%
  Action adjustment        open
  Responsiveness            33.3% to 66.7%
  Interaction selectivity  open
  Autonomy                 open
...
Status: incomplete
  - 1 of 10 scored items waits for the judge: which action was the first response to the new request (1 item).
```

**5. Resolve any open judge questions.** If the report lists questions for a judge, configure an OpenAI-compatible model in [`judge.yaml`](configs/examples/judge.yaml) and score the same run again. This reuses the recorded trials.

```bash
cp configs/examples/judge.yaml judge.yaml
$EDITOR judge.yaml
export DUPLEXCUA_JUDGE_API_KEY=...
uv run duplexcua doctor --judge judge.yaml
uv run duplexcua score --judge judge.yaml
```

The ten quickstart items check that your setup works. They are too few to compare systems, and two of the five metrics stay `n/a` because the subset does not contain the item types they need. For a full result use `--tasks all`, or run the applications in parallel and combine the runs with `uv run duplexcua merge`. A run has no overall cost or connection time limit unless you [set one](docs/running.md#limits-and-the-ledger). The [walk-through](docs/quickstart.md) covers all of this, resuming and troubleshooting.

## Reading a result

| Metric | What it says |
| --- | --- |
| **Task success** | Share of all assigned items whose task was completed correctly |
| **Action adjustment** | How often the agent made the requested change after a stop, correction, addition, undo, switch or insertion (mean over the six types) |
| **Responsiveness** | Share of goal changes the agent verifiably acted on, and the median time to its first such action |
| **Interaction selectivity** | Of the tasks solved without interruption, the share still solved when the user talks to somebody else |
| **Autonomy** | Share of solved tasks that needed no help from a reminder |

Most verdicts come from rules over the recorded trial and the final application state. Three kinds of question need the judge. Until they are answered the report says `incomplete` and gives no final metrics. Always publish the judge model with the result. [Scoring](docs/scoring.md) has the exact rules.

## Reference results from the paper

English Web suite, human speech, 421 items per system. These numbers come from the paper. They were not produced by this release.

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

Selectivity and autonomy are given as counts because their denominators differ between systems.

For comparisons with the paper, use the same judge (GPT-6.1-Terra), language, and voice track. See the [FAQ](docs/faq.md#can-i-compare-my-numbers-with-the-paper) for known differences in the Web environment.

[More results from the paper](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results) include Mandarin Chinese, macOS, and synthetic speech.

## Requirements

| | |
| --- | --- |
| Host | Linux on amd64. The Web applications do not run on macOS, Windows or ARM hosts |
| Docker | Docker Engine 28 or newer, Docker Compose 2.24.4 or newer, and permission to use them |
| Python | 3.12 or newer |
| Disk | About 1.2 GB for the dataset, 9 GB for the environment package, 35 GB more for Docker |
| Memory | About 11 GB for all fifteen applications and one trial (estimate). Use `uv run duplexcua env up web --apps ...` to run fewer applications on a small host |
| Network | Access to Hugging Face, to your model, and once to GitHub if you use the Travel application |
| GPU | None for the benchmark. Your own model servers may need one |

**Security note**

The benchmark apps use known passwords. Run them on a dedicated host or one shared only with trusted users.

## Scope of this release

| | Status in 1.1.1 |
| --- | --- |
| Web suite, English and Chinese, human and synthetic speech | Runs and scores |
| macOS suite | Run `uv run duplexcua tasks list --suite macos --tasks supported` to see which items your dataset and runtime can run. Report the selection alongside the score. See the [macOS guide](docs/environments/macos.md). |
| What the agent sees | Accessibility-tree text. Screenshot modes are not included |
| Evaluating a general agent over the network, or a finished product through its own interface | Not supported in 1.1.1 |

Section 5 of the paper describes a separate study of a finished product. The dataset includes the results in `results/skydive.csv`. The study used a different protocol, so its scores cannot be compared directly with the Web reference results. See the [roadmap](docs/roadmap.md).

## License

The code in this repository is under [Apache-2.0](LICENSE). It contains no benchmark items or recordings.

The dataset is licensed separately, under the CyboPal Benchmark Evaluation License 1.1, for evaluation only. You may not train on it or redistribute it. `uv run duplexcua fetch` downloads it with your own account after you accept the terms on Hugging Face. See [the data page](docs/data.md) and the [license scope](LICENSE_SCOPE.md). The applications in the environment package keep their own licenses.

Please keep task texts, transcripts and recordings out of public issues in this repository. [Contributing](CONTRIBUTING.md) explains how to report a problem without them. For anything about the data, write to [lab@cybopal.com](mailto:lab@cybopal.com).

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

When reporting results, include the code version, dataset revision, and judge model, if used.

## Authors and acknowledgments

We thank our colleagues for recording the English and Mandarin scripts and the CyboPal team for feedback on the tasks and evaluation tools.
