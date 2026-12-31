<div align="center">

# DuplexCUA-Bench

**全双工语音智能体的计算机操作评测 · [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** 个测试用例 · **29** 款应用 · **14** 种交互类型

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Browser Docker](https://img.shields.io/badge/Browser-Docker-1964c7?style=for-the-badge&logo=docker&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-browser-docker)
[![macOS Lume](https://img.shields.io/badge/macOS-Lume-183047?style=for-the-badge&logo=apple&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume)

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white)](#快速开始)
[![Code License Apache-2.0](https://img.shields.io/badge/Code%20License-Apache--2.0-2d6a4f)](LICENSE)

**[项目主页](https://lab.cybopal.com/full-duplex-cua-bench)** · **[论文](https://arxiv.org/pdf/2612.32416)** · **[快速开始](#快速开始)** · **[引用](#引用)** · **[English](README.md)**

</div>

**DuplexCUA-Bench 用于评测全双工语音智能体在 Web 和 macOS 应用中执行任务的能力。**

每个测试用例（文档和命令行中称为 item）包含一项应用内的任务、用户说话的内容和时机，以及预期的最终状态。Web 评测覆盖 15 款应用，421 个测试用例各有英语和普通话两个版本。macOS 评测覆盖 14 款应用，共 274 个英语测试用例。每个测试用例都提供真人录音和合成语音。

[查看部分测试用例 →](https://lab.cybopal.com/full-duplex-cua-bench#trajectories)

## 📢 更新动态

- **2026-12-22** · 首次公开发布 DuplexCUA-Bench，包括论文、代码、数据集以及 Web 和 macOS 评测环境。

<a name="快速开始"></a>

## 🚀 快速开始

### 1. 准备工作

请登录 Hugging Face，在[数据集页面](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)接受使用条款。

| 评测套件 | 主机要求 | 磁盘空间 |
| --- | --- | --- |
| [Web](docs/environments/web.md#what-you-need) | Linux x86-64，Docker Engine 28+，Compose 2.24.4+ | 约 45 GB 可用空间 |
| [macOS](docs/environments/macos.md#preparing-a-seed) | 搭载 Apple 芯片的专用 Mac，macOS 26 或更高版本，APFS，Lume 0.9.0 | 下载约 23 GB 的镜像后，仍需至少 80 GiB 可用空间 |

我们使用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 管理 Python 环境和依赖。如果还没有安装 uv，在 **Linux 或 macOS** 上都可以运行以下命令。

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

在 **macOS** 上，也可以通过 Homebrew 安装（`brew install uv`）。

### 2. 安装

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
```

### 3. 下载数据集

用接受条款的账号登录。如果用的是细粒度令牌（fine-grained token），需要勾选“Read access to contents of all public gated repos you can access”这一权限。`fetch` 会下载两个套件的任务和录音，共约 1.2 GB，保存到 `~/.cache/duplexcua/data`。如需更换目录，请设置 `DUPLEXCUA_DATA`。

```bash
uv run hf auth login
uv run duplexcua fetch
```

### 4. 接入智能体

智能体是你要评测的模型或系统。它需要接收流式音频、以语音回复、读取文本形式的页面，并通过评测提供的工具执行操作。你可以在这套接口[之后运行自己的规划器](docs/models.md#an-agent-with-its-own-planner)，报告结果时请加以说明。目前不支持依赖截图或使用自带电脑操作工具的智能体。

| 你已有的系统 | 需要做的事 | 模板 |
| --- | --- | --- |
| 托管的实时语音 API（OpenAI、Gemini、Qwen、Grok、Seeduplex） | 填写模型 ID 和密钥 | [对应服务商](docs/models.md#realtime-protocols)的模板 |
| 自己的语音模型或智能体 | 按 [OpenAI Realtime 格式](docs/realtime_server.md)提供服务 | `openai_realtime.yaml` |
| 支持工具调用的文本模型（仅限 Web） | 编写提供语音识别和语音合成的[语音服务](docs/protocols/cascade.md#speech-servers) | `cascade.yaml` |
| 支持工具调用的音频输入模型（仅限 Web） | 编写同样的语音服务 | `omni.yaml` |

从 [`configs/examples/`](configs/examples/) 复制一个模板并保存为 `model.yaml`。这就是模型配置文件，即传给 `--model` 的文件。下面的例子接入自己搭建的 Realtime 格式服务。

```bash
cp configs/examples/openai_realtime.yaml model.yaml
export MY_MODEL_API_KEY="your-api-key"
```

> [!IMPORTANT]
> 在 `model.yaml` 中填写 `model` 和 `endpoint`。`api_key_env` 填的是存放密钥的环境变量的名字，这里是 `MY_MODEL_API_KEY`。
>
> **不要把密钥本身写进配置文件**。配置文件会被复制到每次运行的结果目录里。

使用 `cascade` 或 `omni` 时，还需运行 `uv sync --python 3.12 --extra cascade`。各种情况的细节见[接入智能体](docs/models.md)。

评测会把用户录音和页面文本发送给你的智能体。按照[数据集许可](docs/data.md#license-in-plain-words)，只有在服务商保护这些数据、不用于训练或其他用途、并在处理后删除的前提下，才可以使用托管服务。

### 5. 配置裁判模型

评分主要由规则完成。少数问题需要有人读记录才能判断：用户改了要求之后，哪个动作算是开始响应；一句提醒有没有起作用；一段语音回答对不对。这些问题由另一个模型来回答，称为裁判（judge）。它是你自己提供的对话模型，与被评测的智能体无关。

```bash
cp configs/examples/judge.yaml judge.yaml
export DUPLEXCUA_JUDGE_API_KEY="your-api-key"
```

> 在 `judge.yaml` 中填写 `endpoint` 和 `model`。任何兼容 OpenAI 的对话接口都可以，例如 `https://api.your-provider.example/v1`。和模型配置一样，`api_key_env` 填的是变量名，不是密钥。

检查裁判是否可用。这会向它发送一次不含评测内容的测试请求。在 Mac 上需加 `--suite macos`。

```bash
uv run duplexcua doctor --judge judge.yaml
```

- **只在需要时才调用**。规则每留下一个待定问题，裁判才收到一次请求（证据不足时至多再问三次）；规则能判定的用例不会调用它。在我们的一次运行中，71 个 Web 用例共产生 14 个问题。
- **不配置裁判，报告不完整**。评测照常进行，但带有待定问题的用例没有结论，报告会标记为 `INCOMPLETE`，受影响的指标不是最终值。之后可以用 `uv run duplexcua score --judge judge.yaml` 补判，不需要重跑评测。
- **裁判是结果的一部分**。论文使用 GPT-6.1-Terra。报告分数时请注明所用的裁判模型。细节见[评分说明](docs/scoring.md#the-judge)。

### 6. 试运行

这一步只运行少量测试用例，用来确认整个环境能跑通。它的分数不是基准结果：要比较不同智能体，请在之后[运行完整套件](#7-运行完整套件)。检查和评测都可能产生费用。

请逐条运行，上一条成功后再运行下一条。

**Web** — 10 个测试用例，使用英语真人录音，环境就绪后约需 20 分钟。Web 应用使用已知密码，请仅与可信用户共用主机。

```bash
# 下载应用和浏览器的打包文件（9 GB，只需一次）
uv run duplexcua env pull web

# 检查主机、数据集和环境包；向智能体和裁判各发送一次测试请求
uv run duplexcua doctor --suite web --model model.yaml --judge judge.yaml

# 把镜像载入 Docker 并启动应用，运行数据集 quickstart 集合中的 10 个测试用例，
# 评分、打印报告，然后停止应用
uv run duplexcua run --suite web --model model.yaml --judge judge.yaml --tasks quickstart
```

**macOS** — “便笺”（Stickies）中的一个测试用例。这个测试用例几分钟即可跑完。

```bash
# 下载虚拟机镜像（23 GB，只需一次）
uv run duplexcua env pull macos

# 把镜像导入为虚拟机（只需一次）；每个测试用例都在它的一份副本里运行，结束后副本被删除
uv run duplexcua env up macos

# 检查主机、数据集和虚拟机；向智能体和裁判各发送一次测试请求
uv run duplexcua doctor --suite macos --model model.yaml --judge judge.yaml

# 运行测试用例 CTL-ST-01，评分并打印报告
uv run duplexcua run --suite macos --model model.yaml --judge judge.yaml --tasks CTL-ST-01
```

如果 `doctor` 报告模型端点拒绝了连接，请加上 `--verbose` 再运行一次。它会打印服务端给出的原因，例如模型 ID 不存在或服务暂时不可用。这段文字来自服务端，可能包含你的账号信息，分享输出前请先看一遍。

`run` 会打印报告，并将[执行轨迹和评分](docs/running.md#the-run-directory)保存在 `runs/` 下。Web 报告显示 `10 with a result` 或 macOS 报告显示 `1 with a result`，表示所有测试用例都已跑完；显示 `Status: complete`，表示没有待定的问题。

### 7. 运行完整套件

基准结果来自完整套件：一种语言的全部 421 个 Web 测试用例，或当前支持的全部 macOS 测试用例。用 `--tasks` 选择测试用例。

```bash
uv run duplexcua run --suite web --model model.yaml --judge judge.yaml --tasks all
uv run duplexcua run --suite macos --model model.yaml --judge judge.yaml --tasks supported
```

完整运行需要数小时，可以中途停止再继续。开始之前，Web 请阅读 [Run a full suite](docs/running.md#run-a-full-suite)，macOS 请阅读 [Running a scored trial](docs/environments/macos.md#running-a-scored-trial)。

[Running](docs/running.md) 列出了全部命令和选项：[`--tasks` 的其他写法](docs/running.md#selecting-items)（单个用例、某个应用、某类用例）、中文用例和合成语音、费用上限，以及继续一次运行。

<a name="评测结果"></a>

## 📊 评测结果

在英语 Web 评测中，GPT-Realtime 2.1 和 GPT-Live 1.1 (Astra) 的任务成功率相近（45.6% 和 46.6%），但动作调整得分相差很大（57.2% 和 16.1%）。

| 系统 | 任务成功率 | 动作调整 | 响应能力（耗时中位数） | 交互选择性 | 自主性 |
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

数据来自[论文表 4](https://arxiv.org/pdf/2612.32416#page=9)。每个系统评测 421 个测试用例，使用真人录音，裁判模型为 GPT-6.1-Terra。[更多结果](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results)涵盖普通话、macOS 和合成语音。

- **任务成功率**是正确完成的测试用例占全部测试用例的比例。
- **动作调整**按停止、纠正、追加、撤销、切换和插入六类分别计算调整成功率，再取平均值。
- **响应能力**衡量需要新动作时，智能体发出相关工具调用的比例。耗时从用户说完新要求算到首次相关调用，中位数只统计能精确计时的响应。
- **交互选择性**衡量用户转而与他人交谈时，智能体仍能完成任务的比例。只统计对应对照用例已通过的测试用例。
- **自主性**衡量智能体在已通过的测试用例中，有多大比例是独立完成的。只有起到帮助作用的提醒才会影响得分。

具体规则见[评分说明](docs/scoring.md)。与上表对比之前，请先阅读[常见问题](docs/faq.md#can-i-compare-my-numbers-with-the-paper)。

<a name="路线图"></a>

## 🗺️ 路线图

- [ ] 在 macOS 上运行 Cascade 和 Omni。论文报告了这两项成绩，公开版目前只能在 Web 上运行它们。
- [ ] 支持使用自带电脑操作工具的智能体。
- [ ] 通过产品自身的界面评测成品。

其余计划和已知问题见[路线图文档](docs/roadmap.md)。

<a name="数据与许可"></a>

## 📄 数据与许可

代码采用 [Apache-2.0](LICENSE) 许可，仓库不含测试用例。数据集单独授权，仅限评测，禁止用于训练或再分发（[详情](docs/data.md)，[许可范围](LICENSE_SCOPE.md)）。

请勿在公开 Issue 中粘贴任务文本、转写文本或上传录音。[贡献指南](CONTRIBUTING.md)介绍了如何在不泄露这些内容的情况下报告问题。数据相关问题请联系 [lab@cybopal.com](mailto:lab@cybopal.com)。

<a name="引用"></a>

## 📝 引用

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

报告成绩时，请注明代码版本、数据集版本和裁判模型。

感谢参与英语和普通话录音的同事，以及对任务和评测工具提出反馈的 CyboPal 团队。
