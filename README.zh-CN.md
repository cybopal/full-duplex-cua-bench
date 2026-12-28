<div align="center">

# DuplexCUA-Bench

**全双工语音智能体的计算机操作评测 · [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** 个评测条目 · **29** 款应用 · **14** 种交互类型

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Code License Apache-2.0](https://img.shields.io/badge/Code-Apache--2.0-2d6a4f?style=for-the-badge)](LICENSE)
[![Data License Evaluation Only](https://img.shields.io/badge/Data-Evaluation%20Only-7253a0?style=for-the-badge)](#数据与许可)

**[项目主页](https://lab.cybopal.com/full-duplex-cua-bench)** · **[论文](https://arxiv.org/pdf/2612.32416)** · **[文档](docs/index.md)** · **[English](README.md)**

</div>

DuplexCUA-Bench 评测语音智能体在操作电脑时如何应对用户的插话。用户可能临时改口、要求停止操作，也可能只是在跟别人聊天。评测把语音和界面操作记录在同一条时间线上，测量智能体何时作出响应，并检查应用的最终状态是否符合用户的意图。

<p align="center">
  <a href="docs/overview.pdf"><img src="docs/overview.svg" width="100%" alt="同一歌单任务的六组交互、五款 Web 应用的界面示例、英语 Web 评测结果对比，以及智能体撤销复制操作的时间线。"></a>
  <br>
  <em>总览（论文图 1）</em> · <a href="docs/overview.pdf">查看大图</a>
</p>

**同一个任务，两种交互。** 每个任务都有一道对照题和若干变体，区别在于用户何时说话、怎么说。以图 1 为例，用户要求智能体把一首歌从原歌单复制到另一个歌单，再删除原歌单。

| 题目 | 用户做了什么 | 检查什么 |
| --- | --- | --- |
| `control`（对照） | 说完要求后不再插话 | 智能体先复制歌曲，再删除原歌单 |
| `undo`（撤销） | 复制完成后改口，要求保留原歌单，并移除刚复制的歌曲 | 智能体先复制歌曲，再移除副本，两个歌单的曲目和顺序都与最初一致 |

421 道 Web 题各有英语和普通话两个版本，加上 274 道 macOS 英语题，共 421 × 2 + 274 = 1,116 个评测条目。14 种题型见[概念说明](docs/concepts.md#item-types)。

## 评测结果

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

数据来自[论文表 4](https://arxiv.org/pdf/2612.32416#page=9)。每个系统评测 421 道题，使用真人录音，裁判模型为 GPT-6.1-Terra。[更多结果](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results)涵盖普通话、macOS 和合成语音。

- **任务成功率**是正确完成的题目占全部评测题目的比例。
- **动作调整**按停止、纠正、追加、撤销、切换和插入六类分别计算调整成功率，再取平均值。
- **响应能力**衡量需要新动作时，智能体发出相关工具调用的比例。耗时从用户说完新要求算到首次相关调用，中位数只统计能精确计时的响应。
- **交互选择性**衡量用户转而与他人交谈时，智能体仍能完成任务的比例。只统计对应对照题已通过的题目。
- **自主性**衡量智能体在已通过的题目中，有多大比例是独立完成的。只有起到帮助作用的提醒才会影响得分。

具体规则见[评分说明](docs/scoring.md)。与上表对比之前，请先阅读[常见问题](docs/faq.md#can-i-compare-my-numbers-with-the-paper)。

## 快速开始

以下示例使用 OpenAI Realtime 协议运行十道 Web 题。需要一台装有 Docker 的 Linux amd64 主机（见[环境要求](#评测套件与环境要求)）、Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。

**1. 安装。**

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
```

**2. 获取数据集和应用。** 请先在[数据集页面](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)接受使用条款。

```bash
uv run hf auth login
uv run duplexcua fetch
uv run duplexcua env pull web
```

**3. 配置模型。** 在配置文件中填入服务地址、模型 ID 和音色，再把密钥写入配置中指定的环境变量。

```bash
cp configs/examples/openai_realtime.yaml model.yaml
$EDITOR model.yaml
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

`doctor` 会检查环境，并与模型建立一次测试会话，可能产生费用。检查通过时显示 `This host is ready.`，否则会列出需要解决的问题。

**4. 运行并查看报告。** 这一步会调用你的模型，可能产生费用，约需 20 分钟。

```bash
uv run duplexcua run --model model.yaml --tasks quickstart
uv run duplexcua report
```

报告中应显示 `SUBSET: 10 of 421`。如果有问题等待裁判判定，可以[用裁判模型对已有记录重新评分](docs/quickstart.md#7-score-with-a-judge)。这十道题用于检查环境。比较不同系统时，请用 `--tasks all` 运行[完整套件](docs/quickstart.md#run-a-full-suite)。

## 评测你自己的系统

你的系统需要使用评测提供的工具。Web 支持下列三种接入方式。在 Mac 上运行前，请先确认 [macOS 支持的协议](docs/environments/macos.md#running-a-scored-trial)。

| 你的系统 | 你需要提供 | 配置示例 |
| --- | --- | --- |
| **实时语音模型**，通过同一条连接接收音频、返回音频和工具调用 | WebSocket 地址、模型 ID 和 API 密钥 | [`openai_realtime.yaml`](configs/examples/openai_realtime.yaml) |
| **支持工具调用的文本模型**（级联） | 兼容 OpenAI 的对话服务、语音识别服务和语音合成服务 | [`cascade.yaml`](configs/examples/cascade.yaml) |
| **音频输入模型**，以文本作答并调用工具 | 支持音频输入且兼容 OpenAI 的对话服务、语音合成服务，以及仅用于诊断的语音识别服务 | [`omni.yaml`](configs/examples/omni.yaml) |

使用 `cascade` 或 `omni` 时，请用 `uv sync --python 3.12 --extra cascade` [安装语音检测器](docs/quickstart.md#2-install)。评测框架提供参考智能体，负责处理对话轮次和打断。成绩反映模型、参考智能体和语音服务的整体表现。详见[支持的协议](docs/models.md)。

## 评测套件与环境要求

| 套件 | 题目 | 主机 | 可用磁盘 | 1.1.1 版支持情况 |
| --- | --- | --- | --- | --- |
| **Web** | 15 款应用，英语和普通话各 421 道题 | Linux amd64，Docker Engine 28 及以上，Docker Compose 2.24.4 及以上 | 约 45 GB | 支持真人录音和合成语音 |
| **macOS** | 14 款应用，274 道英语题 | 搭载 Apple 芯片的专用 Mac，macOS 26、APFS、Lume 0.9.0 | 下载 22.89 GB 镜像后仍需至少 80 GiB 可用空间 | [可评测的题目](docs/environments/macos.md#running-a-scored-trial)取决于当前环境 |

评测框架本身不需要 GPU。智能体通过辅助功能树的文本获取界面信息。当前版本不支持截图输入，也不支持[通过成品自身的界面进行评测](docs/roadmap.md)。

评测应用使用已知密码。请在专用主机上运行，或只与可信用户共用主机。

## 文档

| 我想 | 阅读 |
| --- | --- |
| 跑完整套题、断点续跑、并行运行 | [快速开始详细指南](docs/quickstart.md) |
| 了解一次试验做了什么 | [概念说明](docs/concepts.md) |
| 接入模型或新增协议 | [接入模型](docs/models.md)、[扩展](docs/extending.md) |
| 了解指标和裁判模型 | [评分说明](docs/scoring.md) |
| 查询命令、上限和运行目录 | [运行](docs/running.md) |
| 在 macOS 上运行 | [macOS 环境](docs/environments/macos.md) |
| 确认可比性、费用和数据规则 | [常见问题](docs/faq.md)、[数据说明](docs/data.md) |

## 数据与许可

代码采用 [Apache-2.0](LICENSE) 许可，仓库不含评测题目。数据集单独授权，仅限评测，禁止用于训练或再分发（[详情](docs/data.md)，[许可范围](LICENSE_SCOPE.md)）。

请勿在公开 Issue 中粘贴题目、转写文本或上传录音。[贡献指南](CONTRIBUTING.md)介绍了如何在不泄露这些内容的情况下报告问题。数据相关问题请联系 [lab@cybopal.com](mailto:lab@cybopal.com)。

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

报告成绩时，请注明代码版本、数据集版本和裁判模型。

感谢参与英语和普通话录音的同事，以及对任务和评测工具提出反馈的 CyboPal 团队。
