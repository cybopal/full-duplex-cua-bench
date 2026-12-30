# Documentation

Start with the [quickstart in the README](../README.md#quickstart). Read [concepts](concepts.md) when you want to know what a trial does and what the numbers mean.

| Page | Read it to |
| --- | --- |
| [Concepts](concepts.md) | Understand a trial: the simulated user, triggers, reminders, how a trial ends, what is recorded, how it is scored |
| [Your agent](models.md) | See what can be evaluated; choose a protocol; write a model profile |
| [Running](running.md) | Read the output of a run; run a full suite, resume, run in parallel; look up commands, the run directory, exit codes, limits and the constants of a trial; solve common problems |
| [Scoring](scoring.md) | Configure the judge; look up the rules and metrics; see how results relate to the paper |
| [Data](data.md) | See what the dataset contains, what its license allows and how it is verified |
| [Web environment](environments/web.md) | Deploy the applications; known limitations |
| [macOS environment](environments/macos.md) | Prepare a Lume seed and run scored macOS trials |
| [Extending](extending.md) | Add a protocol, a check or a platform |
| [Roadmap](roadmap.md) | See what comes next and which known issues are open |
| [FAQ](faq.md) | Comparability, judge, cost, data access, reporting problems |

Reference:

| Page | Content |
| --- | --- |
| [Trace v1](trace.md) | The event timeline of a trial, field by field |
| [Environment service interface](../env-images/web/ENV_API.md) | The versioned interface between `duplexcua` and the application images |
| Protocols | [`openai_realtime`](protocols/openai_realtime.md), [`delegating_realtime`](protocols/delegating_realtime.md), [`gemini_live`](protocols/gemini_live.md), [`grok`](protocols/grok.md), [`nemotron`](protocols/nemotron.md), [`qwen_realtime` and `qwen_live`](protocols/qwen.md), [`seeduplex`](protocols/seeduplex.md), [`cascade`](protocols/cascade.md), [`omni`](protocols/omni.md) |
