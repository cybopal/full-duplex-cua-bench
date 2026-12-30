# FAQ

## Can I compare my numbers with the paper?

With care. These conditions must match:

- **Judge.** The paper used GPT-6.1-Terra. A result with another judge is complete, but it is not on the same basis.
- **Items.** The full suite, not a subset.
- **Language and voice track.** Human and synthetic speech give clearly different numbers.
- **Observation.** Accessibility-tree text, as in this release.

Even then some differences remain:

- **Environment.** The shop's start page lacks a block that the paper's installation showed, and two of the 15 applications have a later build of their data. No check depends on this as far as we know. See [Web environment](environments/web.md#things-to-know).
- **Date.** Some pages show different content depending on the day of the run.
- **Chance.** Models and services vary from run to run. Differences of a few items mean little. The paper's intervals describe variation between tasks, not between runs.
- **Services change.** A provider may serve a different model under the same name.

If the comparison matters, run the paper's system yourself, under the same conditions as yours.

## Can I compare Skydive with the systems in the main results table?

No. [Section 5 of the paper](https://arxiv.org/pdf/2612.32416#page=11) evaluated Skydive through its own interface on a subset of the English items. The study used screen recordings, input events and application state because Skydive did not expose tool calls. It also omitted reminders. These differences make the scores unsuitable for direct comparison. The dataset lists them separately in `results/skydive.csv`.

## Does the scorer reproduce the paper's tables?

For the Web suite, yes as far as it can be checked: on 9,239 of the paper's 9,262 Web rows, every task verdict equals the paper's. For macOS, some rows of the paper rest on the conclusion of a person about a single trial, or on evidence that is not archived. There the public rules can give a lower value, by up to 2.2 points of task success. [How results relate to the paper's tables](scoring.md#how-results-relate-to-the-papers-tables) has the numbers.

## Is this a kit to reproduce the paper?

No. It is a benchmark for evaluating your own system. The paper's results serve as reference points. The scripts that made its tables and figures are not included.

## Why do I need a judge model?

A [judge](scoring.md#the-judge) resolves questions the rules leave open about spoken answers, the first action in response to a new request, and whether a reminder helped. If any such questions remain, the report is `incomplete`. You can score the same run again with a judge. Runs that the rules fully resolve need no judge.

## Which judge should I use?

GPT-6.1-Terra if you want to be close to the paper. Otherwise any capable model behind an OpenAI-compatible endpoint that accepts the [request settings](scoring.md#what-the-endpoint-must-accept) and reads English and Chinese. Test the endpoint with `uv run duplexcua doctor --judge judge.yaml`. Keep it the same for all systems you compare, and publish its name.

## What does a run cost?

A full Web run in one language has 421 items. Budget for about one to four minutes of audio in each direction per session, plus page texts of up to 40,000 characters after each action. [Retries](running.md#attempts) and judge requests can add to the cost. Try the ten quickstart items first and look at the usage your provider reports. Protocols that keep every page in the context cost far more per item than the audio suggests; see [Gemini Live](models.md#gemini-live-context-and-cost).

To limit the entire run, use [`--max-connection-seconds` or `--max-cost-usd`](running.md#limits-and-the-ledger) where supported. The progress lines and the report show what the run has used.

## How long does it take?

Allow about 1.6 to 2.3 minutes per Web item, or roughly 11 to 16 hours for a full language when running sequentially. You can [run applications in parallel](running.md#run-several-trials-at-the-same-time) and merge the runs into one result.

## Can I run it on a Mac, on Windows or on ARM?

The Web suite requires a Linux amd64 host. The [macOS suite](environments/macos.md) runs on a dedicated Apple silicon Mac with macOS 26 or later and Lume 0.9.0. You can also list items, check a model profile and score saved runs on a Mac. Windows hosts are unsupported.

## Which macOS items can I run?

Run `uv run duplexcua tasks list --suite macos --tasks supported`. The list depends on the setup plans in your dataset and the capabilities of the guest service. An explicit selection that includes an unsupported item stops before any trials start. If your installation still rejects all macOS runs, check whether you are using the original 1.0.0 release. See the [macOS guide](environments/macos.md).

## Why is the data not in the repository?

To keep it out of training data, and because the recordings have a license of their own. See [Data](data.md#why-the-data-is-not-in-the-repository).

## May I use a hosted model or judge?

Yes, if the provider uses the inputs only for your trial, does not train on them and deletes them afterwards. See [the license summary](data.md#license-in-plain-words).

## Can I fine-tune on the items, or on traces of my runs?

No. The dataset license forbids both.

## Can I evaluate my own agent, not only a model?

Yes, if your agent takes streaming audio, replies with audio, reads pages as text and performs every computer action through the benchmark's tools. It connects through a [supported protocol](models.md#choose-a-protocol), and your own planner may [run behind that interface](models.md#an-agent-with-its-own-planner). Agents that need screenshots or control the computer through their own tools are not supported; see the [roadmap](roadmap.md).

## Cascade scored higher than audio input. Is hearing the audio worse?

You cannot conclude that. The two reference agents differ in several components at once. See [what their scores mean](models.md#what-their-scores-mean).

## How do I report a problem without leaking items?

Give the item id, the version, the end reason and the error message. Leave out what the user says, page texts, transcripts, recordings and traces. [Contributing](../CONTRIBUTING.md#report-a-problem) has a checklist.
