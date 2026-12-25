<div align="center">

# DuplexCUA-Bench

**全双工语音智能体的计算机操作评测 · [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** 个评测条目 · **29** 款应用 · **14** 种交互类型

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Browser Docker](https://img.shields.io/badge/Browser-Docker-1964c7?style=for-the-badge&logo=docker&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-browser-docker)
[![macOS Lume](https://img.shields.io/badge/macOS-Lume-183047?style=for-the-badge&logo=apple&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume)

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white)](#环境要求)
[![Code License Apache-2.0](https://img.shields.io/badge/Code%20License-Apache--2.0-2d6a4f)](LICENSE)
[![Data License Evaluation Only](https://img.shields.io/badge/Data%20License-Evaluation%20Only-7253a0)](#许可)

**[项目主页](https://lab.cybopal.com/full-duplex-cua-bench)** · **[论文 (PDF)](https://arxiv.org/pdf/2612.32416)** · **[快速开始](#快速开始)** · **[引用](#引用)**

[English](README.md) | 简体中文

</div>

DuplexCUA-Bench 评测语音智能体在操作电脑时能否听懂并回应用户的插话。用户可能临时改口、要求停止操作，也可能只是在跟别人聊天。评测会把语音和界面操作放在同一条时间线上，记录智能体何时作出响应，并检查应用的最终状态是否符合用户的意图。

Web 端覆盖 15 款应用，同一组 421 道题分别提供英语和普通话版本。macOS 数据集包含 14 款应用的 274 道英语题。可以在专用 Mac 上[运行支持的题目并判分](docs/environments/macos.md#running-a-scored-trial)。

<p align="center">
  <a href="docs/overview.pdf"><img src="docs/overview.svg" width="100%" alt="同一歌单任务的六组交互、五款 Web 应用的界面示例、英语 Web 评测结果对比，以及智能体撤销复制操作的时间线。"></a>
  <br>
  <em>DuplexCUA-Bench 总览（论文图 1）</em> · <a href="docs/overview.pdf">查看大图</a> · <a href="https://arxiv.org/pdf/2612.32416">阅读论文</a>
</p>

[评测对象](#评测对象) · [快速开始](#快速开始) · [解读结果](#解读结果) · [论文参考成绩](#论文参考成绩) · [环境要求](#环境要求) · [发布范围](#发布范围) · [文档索引](docs/index.md)

## 评测对象

评测对象是接入基准的**整个系统**。请根据模型提供的接口选择接入方式。

| 接入方式 | 你需要提供 | 配置示例 | 协议说明 |
| --- | --- | --- | --- |
| **实时语音接口**，通过同一条连接收发音频并调用工具 | WebSocket 地址、模型 ID 和 API 密钥 | [`openai_realtime.yaml`](configs/examples/openai_realtime.yaml) | [`openai_realtime`](docs/protocols/openai_realtime.md) 和[其他实时协议](docs/models.md#realtime-speech-interface) |
| **级联模型**，由文本模型调用工具 | 兼容 OpenAI 的对话服务、语音识别服务和语音合成服务 | [`cascade.yaml`](configs/examples/cascade.yaml) | [`cascade`](docs/protocols/cascade.md) |
| **音频输入大模型**，接收音频，以文本作答并调用工具 | 支持音频输入且兼容 OpenAI 的对话服务、语音合成服务和语音识别服务（仅用于诊断） | [`omni.yaml`](configs/examples/omni.yaml) | [`omni`](docs/protocols/omni.md) |

后两种接入方式使用基准提供的**参考智能体**。它负责处理对话轮次和插话，协调模型与语音服务。成绩反映的是它们协同工作的表现，详见[如何解读参考智能体的成绩](docs/models.md#reference-agents-and-what-their-scores-mean)。

## 快速开始

准备一台装有 Docker 的 Linux amd64 主机，预留约 45 GB 磁盘空间。详见[环境要求](#环境要求)。大部分准备时间用于下载。下载完成后，跑完十道示例题约需 20 分钟。

**1. 安装。** 先安装 Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。以下示例使用实时语音模型。

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
uv run duplexcua --version
```

如果使用 `cascade` 或 `omni`，请用 `uv sync --python 3.12 --extra cascade` 安装[本地语音活动检测器](docs/quickstart.md#2-install)。

**2. 获取数据集和应用。** 在[数据集页面](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)阅读并接受使用条款，然后登录并下载。

```bash
uv run hf auth login
uv run duplexcua fetch               # 题目和语音，约 1.2 GB
uv run duplexcua env pull web        # 容器镜像，约 9 GB
```

**3. 配置模型。** 复制适用的配置文件，填入服务地址和模型 ID，再将密钥写入配置中指定的环境变量。

```bash
cp configs/examples/openai_realtime.yaml model.yaml
$EDITOR model.yaml
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

对于 Web 套件，`doctor` 会检查主机、Docker、磁盘、内存、数据集、应用和模型配置，并与模型建立一次测试会话。通过时会显示 `0 failure(s) ... This host is ready.`，否则会列出需要解决的问题。

**4. 运行十道题并查看报告。** 这一步会调用你的模型，可能产生费用。

```bash
uv run duplexcua run --model model.yaml --tasks quickstart
uv run duplexcua report
```

`run` 会启动所需的应用，每道题运行一次，评分后关闭应用。下面的报告示例仅用于说明格式。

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

**5. 处理待裁判的问题。** 如果报告中有待裁判的问题，请在 [`judge.yaml`](configs/examples/judge.yaml) 中配置一个兼容 OpenAI 接口的裁判模型，再对已有运行记录评分，无需重跑任务。

```bash
cp configs/examples/judge.yaml judge.yaml
$EDITOR judge.yaml
export DUPLEXCUA_JUDGE_API_KEY=...
uv run duplexcua doctor --judge judge.yaml
uv run duplexcua score --judge judge.yaml
```

这十道题用于检查环境能否正常运行，样本量不足以比较不同系统。由于没有涵盖所有必要的题型，五项指标中有两项会显示 `n/a`。要跑完整套题，请使用 `--tasks all`。也可以按应用并行运行，再用 `uv run duplexcua merge` 合并结果。默认不限制整次运行的总费用和总连接时长，可以[自行设置上限](docs/running.md#limits-and-the-ledger)。[详细指南](docs/quickstart.md)还介绍了断点续跑和故障排查。

## 解读结果

| 指标 | 含义 |
| --- | --- |
| **任务成功率** | 全部分配的题目中，智能体正确完成任务的比例 |
| **动作调整** | 用户要求停止、纠正、追加、撤销、切换或插入任务时，智能体按要求调整操作的比例，取六类的平均值 |
| **响应能力** | 用户改变目标后，能确认智能体已采取相应行动的比例，以及首次采取相应行动的耗时中位数 |
| **交互选择性** | 在没有插话时能完成的任务中，用户转而与他人交谈时仍能完成的比例 |
| **自主性** | 已完成的任务中，智能体无需提醒即可完成的比例 |

大多数判定由规则根据运行记录和应用的最终状态作出。有三类问题需要裁判模型判断。在这些问题得到回答之前，报告会显示 `incomplete`，不提供最终指标。发布结果时请一并注明裁判模型。详见[评分规则](docs/scoring.md)。

## 论文参考成绩

下表摘自论文。各系统均使用英语 Web 套件的真人录音，每个系统评测 421 道题。这些成绩来自论文实验，本次发布未重新测量。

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

各系统计算交互选择性和自主性时使用的分母不同，因此这两列同时列出分子和分母。

与论文成绩对比时，请使用与论文相同的裁判模型（GPT-6.1-Terra）、语言和录音类型。Web 环境的已知差异见[常见问题](docs/faq.md#can-i-compare-my-numbers-with-the-paper)。

[论文的更多评测结果](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results)涵盖普通话、macOS 和合成语音。

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 主机 | Linux amd64。Web 应用不支持在 macOS、Windows 或 ARM 主机上运行 |
| Docker | Docker Engine 28 及以上、Docker Compose 2.24.4 及以上，并且当前用户有权使用二者 |
| Python | 3.12 及以上 |
| 磁盘 | 数据集约 1.2 GB，环境包约 9 GB，另为 Docker 预留约 35 GB |
| 内存 | 同时启动 15 款应用并运行一道题，预计需要 11 GB。内存有限时可用 `uv run duplexcua env up web --apps ...` 只启动部分应用 |
| 网络 | 能访问 Hugging Face 和模型服务。使用 Travel 应用还需访问一次 GitHub |
| GPU | 基准本身不需要 GPU。你部署的模型服务可能需要 |

**安全提醒**

评测应用中的部分账号使用已知密码。请在专用主机上运行这些应用，或只与可信用户共用主机。

## 发布范围

| 功能 | 1.1.1 版支持情况 |
| --- | --- |
| Web 套件 | 英语和普通话均支持真人录音和合成语音，可运行和评分 |
| macOS 套件 | 使用 `uv run duplexcua tasks list --suite macos --tasks supported` 查看当前数据集和运行环境支持的题目。报告成绩时请注明选题范围。详见 [macOS 指南](docs/environments/macos.md)。 |
| 智能体的观察方式 | 提供辅助功能树文本，暂不支持截图模式 |
| 通过网络评测通用智能体，或通过成品自身的界面评测 | 1.1.1 版不支持 |

论文第 5 节单独研究了一款成品，结果见数据集中的 `results/skydive.csv`。这项研究采用了不同的评测协议，成绩无法与 Web 参考成绩直接比较。详见[路线图](docs/roadmap.md)。

## 许可

本仓库的代码采用 [Apache-2.0](LICENSE) 许可。仓库不含评测题目或录音。

数据集单独采用 CyboPal Benchmark Evaluation License 1.1，仅限评测，禁止用于训练或再分发。在 Hugging Face 上接受条款后，可用 `uv run duplexcua fetch` 通过自己的账号下载。详见[数据说明](docs/data.md)和[许可范围](LICENSE_SCOPE.md)。环境包中的各款应用保留各自的许可证。

请勿在本仓库的公开 Issue 中粘贴题目、转写文本或上传录音。[贡献指南](CONTRIBUTING.md)介绍了如何在不泄露这些内容的情况下报告问题。数据相关问题请联系 [lab@cybopal.com](mailto:lab@cybopal.com)。

## 引用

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

报告成绩时，请注明代码版本和数据集版本。如使用了裁判模型，也请注明模型名称。

## 致谢

感谢参与英语和普通话录音的同事，以及对任务和评测工具提出反馈的 CyboPal 团队。
