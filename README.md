<div align="center">

# DuplexCUA-Bench

**Benchmarking Full-Duplex Voice Agents for Computer Use by [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** test cases · **29** apps · **14** interaction types

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Browser Docker](https://img.shields.io/badge/Browser-Docker-1964c7?style=for-the-badge&logo=docker&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-browser-docker)
[![macOS Lume](https://img.shields.io/badge/macOS-Lume-183047?style=for-the-badge&logo=apple&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume)

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white)](docs/quickstart.md#2-install)
[![Code License Apache-2.0](https://img.shields.io/badge/Code%20License-Apache--2.0-2d6a4f)](LICENSE)

**[Project Page](https://lab.cybopal.com/full-duplex-cua-bench)** · **[Paper](https://arxiv.org/pdf/2612.32416)** · **[Quickstart](#quickstart)** · **[Citation](#citation)** · **[简体中文](README.zh-CN.md)**

</div>

**DuplexCUA-Bench is a benchmark for evaluating full-duplex voice agents on computer-use tasks across Web and macOS applications.**

The Web suite covers 15 apps. All 421 test cases are available in both English and Mandarin Chinese. The macOS suite includes 274 English test cases across 14 apps. Each test case comes with human recordings and synthetic speech.

[Explore example test cases →](https://lab.cybopal.com/full-duplex-cua-bench#trajectories)

## 📢 Updates

- **2026-12-22** · We released DuplexCUA-Bench, including the paper, code, dataset, and Web and macOS environments.

<a name="quickstart"></a>

## 🚀 Quickstart

### 1. Prerequisites

Sign in to Hugging Face and accept the [dataset terms](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench).

| Suite | Host requirements | Disk space |
| --- | --- | --- |
| [Web](docs/quickstart.md#1-check-the-host) | Linux x86-64, Docker Engine 28+, Compose 2.24.4+ | About 45 GB free |
| [macOS](docs/environments/macos.md#preparing-a-seed) | Dedicated Apple silicon Mac, macOS 26, APFS, Lume 0.9.0 | At least 80 GiB free after downloading the 23 GB image |

We use [uv](https://docs.astral.sh/uv/getting-started/installation/) to manage the Python environment and dependencies. If you don’t have uv yet, run the following command on **Linux or macOS**.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

On **macOS**, you can also use Homebrew (`brew install uv`).

### 2. Installation

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
```

### 3. Download the dataset

Sign in with the account that accepted the terms. `fetch` downloads the tasks and recordings for both suites (about 1.2 GB).

```bash
uv run hf auth login
uv run duplexcua fetch
```

### 4. Configure your agent

Both suites let you [connect your own voice agent](docs/faq.md#can-i-evaluate-my-own-agent-not-only-a-model). It must accept streaming audio, read the app’s accessibility tree as text and call the benchmark’s tools.

Check which realtime protocols your suite supports ([Web](docs/models.md#realtime-speech-interface) or [macOS](docs/environments/macos.md#running-a-scored-trial)). For other protocols, see [how to add an adapter](docs/extending.md#add-a-protocol).

On Web, you can also use the [reference agent](docs/models.md#three-access-types) to evaluate a text model in a cascade or an audio-input model. You’ll need to provide speech services and [install the extra dependencies](docs/quickstart.md#2-install).

Choose a [configuration template](configs/examples/) for your agent’s API. For example, if your server supports the OpenAI Realtime protocol, copy its template.

```bash
cp configs/examples/openai_realtime.yaml model.yaml
```

In `model.yaml`, set `endpoint`, `model` and `output_voice` to your server URL, model ID and voice. Keep the key in the environment variable named by `api_key_env` (`MY_MODEL_API_KEY` in this example).

```bash
export MY_MODEL_API_KEY="your-api-key"
```

### 5. Run an evaluation

Run the commands for your suite. `doctor` checks the environment and opens a test session with your agent. Both the check and the evaluation may incur charges.

**Web** — Run 10 test cases with recorded English speech (about 20 minutes after setup). The apps use known passwords, so share the host only with people you trust.

```bash
uv run duplexcua env pull web &&
uv run duplexcua doctor --suite web --model model.yaml &&
uv run duplexcua run --suite web --model model.yaml --tasks quickstart
```

**macOS** — Set up the virtual machine and run one test case in Stickies.

```bash
uv run duplexcua env pull macos &&
uv run duplexcua env up macos &&
uv run duplexcua doctor --suite macos --model model.yaml &&
uv run duplexcua run --suite macos --model model.yaml --tasks CTL-ST-01
```

`run` prints a report and saves [traces and scores](docs/running.md#the-run-directory) under `runs/`. Look for `10 with a result` on Web or `1 with a result` on macOS to confirm that every trial finished. If any questions are pending, [score the saved run with a judge](docs/scoring.md#the-judge).

To compare agents, run the [full Web suite](docs/quickstart.md#run-a-full-suite) or [all supported macOS test cases](docs/environments/macos.md#running-a-scored-trial).

<a name="results"></a>

## 📊 Results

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

These results come from [Table 4 of the paper](https://arxiv.org/pdf/2612.32416#page=9). Each system ran 421 test cases with human recordings and GPT-6.1-Terra as judge. [More results](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results) cover Mandarin Chinese, macOS and synthetic speech.

- **Task success** measures the share of assigned test cases the agent completed correctly.
- **Action adjustment** averages the success rates for six kinds of change (stop, correction, append, undo, switch and insert).
- **Responsiveness** measures how often the agent issued a relevant tool call when a new action was required. The median covers precisely timed responses, from the end of the request to the first such call.
- **Selectivity** measures how often the agent still succeeded when the user spoke to someone else, counting only tasks where the agent passed the matching control.
- **Autonomy** measures the share of successful test cases completed without help from a reminder.

[Scoring](docs/scoring.md) has the exact rules. Before comparing your numbers with this table, read [the FAQ](docs/faq.md#can-i-compare-my-numbers-with-the-paper).

<a name="data-and-license"></a>

## 📄 Data and License

The code is licensed under [Apache-2.0](LICENSE). The dataset is licensed separately for evaluation only. Training and redistribution are prohibited. See [data terms](docs/data.md) and [license scope](LICENSE_SCOPE.md).

Keep task texts, transcripts and recordings out of public issues. [Contributing](CONTRIBUTING.md) explains how to report a problem without them. For questions about the data, write to [lab@cybopal.com](mailto:lab@cybopal.com).

<a name="citation"></a>

## 📝 Citation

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
