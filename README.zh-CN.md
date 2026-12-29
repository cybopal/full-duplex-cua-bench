<div align="center">

# DuplexCUA-Bench

**全双工语音智能体的计算机操作评测 · [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** 个测试用例 · **29** 款应用 · **14** 种交互类型

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Browser Docker](https://img.shields.io/badge/Browser-Docker-1964c7?style=for-the-badge&logo=docker&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-browser-docker)
[![macOS Lume](https://img.shields.io/badge/macOS-Lume-183047?style=for-the-badge&logo=apple&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume)

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white)](docs/quickstart.md#2-install)
[![Code License Apache-2.0](https://img.shields.io/badge/Code%20License-Apache--2.0-2d6a4f)](LICENSE)

**[项目主页](https://lab.cybopal.com/full-duplex-cua-bench)** · **[论文](https://arxiv.org/pdf/2612.32416)** · **[快速开始](#快速开始)** · **[引用](#引用)** · **[English](README.md)**

</div>

**DuplexCUA-Bench 用于评测全双工语音智能体在 Web 和 macOS 应用中执行任务的能力。**

Web 评测覆盖 15 款应用，421 个测试用例各有英语和普通话两个版本。macOS 评测覆盖 14 款应用，共 274 个英语测试用例。每个用例都提供真人录音和合成语音。

[查看部分测试用例 →](https://lab.cybopal.com/full-duplex-cua-bench#trajectories)

## 📢 更新动态

- **2026-12-22** · 首次公开发布 DuplexCUA-Bench，包括论文、代码、数据集以及 Web 和 macOS 评测环境。

<a name="快速开始"></a>

## 🚀 快速开始

### 1. 准备工作

请登录 Hugging Face，在[数据集页面](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)接受使用条款。

| 评测套件 | 主机要求 | 磁盘空间 |
| --- | --- | --- |
| [Web](docs/quickstart.md#1-check-the-host) | Linux x86-64，Docker Engine 28+，Compose 2.24.4+ | 约 45 GB 可用空间 |
| [macOS](docs/environments/macos.md#preparing-a-seed) | 搭载 Apple 芯片的专用 Mac，macOS 26，APFS，Lume 0.9.0 | 下载约 23 GB 的镜像后，仍需至少 80 GiB 可用空间 |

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

用接受条款的账号登录。`fetch` 会下载两个套件的任务和录音，共约 1.2 GB。

```bash
uv run hf auth login
uv run duplexcua fetch
```

### 4. 配置智能体

两个套件都支持[接入自己的语音智能体](docs/faq.md#can-i-evaluate-my-own-agent-not-only-a-model)。智能体需要能接收实时音频、读取应用的无障碍树文本，并调用 DuplexCUA-Bench 提供的工具。

请先查看 [Web](docs/models.md#realtime-speech-interface) 或 [macOS](docs/environments/macos.md#running-a-scored-trial) 支持的实时协议。如果你的智能体使用其他协议，可以[编写适配器](docs/extending.md#add-a-protocol)。

Web 套件还提供[参考智能体](docs/models.md#three-access-types)，可以将文本模型接入级联系统，也可以直接接入音频输入模型。这两种方式都需要你提供语音服务，并[安装额外依赖](docs/quickstart.md#2-install)。

根据智能体的接口选择[配置模板](configs/examples/)。例如，若你的服务兼容 OpenAI Realtime 协议，可复制以下模板。

```bash
cp configs/examples/openai_realtime.yaml model.yaml
```

在 `model.yaml` 中填写服务地址 `endpoint`、模型 ID `model` 和音色 `output_voice`。将 API 密钥写入 `api_key_env` 指定的环境变量，本例中为 `MY_MODEL_API_KEY`。

```bash
export MY_MODEL_API_KEY="your-api-key"
```

### 5. 运行评测

运行所选套件对应的命令。`doctor` 会检查环境，并与智能体建立一次测试会话。测试会话和评测都可能产生费用。

**Web** — 使用英语真人录音运行 10 个测试用例，环境就绪后约需 20 分钟。Web 应用使用已知密码，请仅与可信用户共用主机。

```bash
uv run duplexcua env pull web &&
uv run duplexcua doctor --suite web --model model.yaml &&
uv run duplexcua run --suite web --model model.yaml --tasks quickstart
```

**macOS** — 配置虚拟机，在“便笺”（Stickies）中运行一个测试用例。

```bash
uv run duplexcua env pull macos &&
uv run duplexcua env up macos &&
uv run duplexcua doctor --suite macos --model model.yaml &&
uv run duplexcua run --suite macos --model model.yaml --tasks CTL-ST-01
```

`run` 会打印报告，并将[执行轨迹和评分](docs/running.md#the-run-directory)保存在 `runs/` 下。Web 报告显示 `10 with a result` 或 macOS 报告显示 `1 with a result`，表示所有用例都已跑完。若仍有待判定的结果，可[用裁判模型对已有记录补评](docs/scoring.md#the-judge)。

要比较不同智能体的表现，请运行[完整的 Web 套件](docs/quickstart.md#run-a-full-suite)或[当前支持的全部 macOS 测试用例](docs/environments/macos.md#running-a-scored-trial)。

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

- **任务成功率**是正确完成的题目占全部评测题目的比例。
- **动作调整**按停止、纠正、追加、撤销、切换和插入六类分别计算调整成功率，再取平均值。
- **响应能力**衡量需要新动作时，智能体发出相关工具调用的比例。耗时从用户说完新要求算到首次相关调用，中位数只统计能精确计时的响应。
- **交互选择性**衡量用户转而与他人交谈时，智能体仍能完成任务的比例。只统计对应对照题已通过的题目。
- **自主性**衡量智能体在已通过的题目中，有多大比例是独立完成的。只有起到帮助作用的提醒才会影响得分。

具体规则见[评分说明](docs/scoring.md)。与上表对比之前，请先阅读[常见问题](docs/faq.md#can-i-compare-my-numbers-with-the-paper)。

<a name="数据与许可"></a>

## 📄 数据与许可

代码采用 [Apache-2.0](LICENSE) 许可，仓库不含评测题目。数据集单独授权，仅限评测，禁止用于训练或再分发（[详情](docs/data.md)，[许可范围](LICENSE_SCOPE.md)）。

请勿在公开 Issue 中粘贴题目、转写文本或上传录音。[贡献指南](CONTRIBUTING.md)介绍了如何在不泄露这些内容的情况下报告问题。数据相关问题请联系 [lab@cybopal.com](mailto:lab@cybopal.com)。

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
