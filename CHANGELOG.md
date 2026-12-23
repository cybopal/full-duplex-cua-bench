# Changelog

Versions of the code. The dataset and the environment package have revisions of their own. Every run records all three.

## 1.1.0

- Run and score supported English macOS items in disposable Lume clones. Use `--tasks supported` to list or select them.

## 1.0.0

First public release.

**Included**

- Web suite: 421 items in English and 421 in Chinese on 15 applications, with human and synthetic speech.
- Three access types: realtime speech interface (eight protocols), cascade and audio-input LLM (one reference agent each).
- `duplexcua` command line: fetch the dataset, manage the environment, check a setup, run, resume, merge runs, score, report.
- Optional limits on the cost and the connection time of a run, and a ledger of what it used.
- Rule-based scoring with a configurable judge model, and the five metrics of the paper.
- A versioned environment package with an environment service inside the images and the browser in a container.
- Trace v1, the event format of a trial.
- macOS suite: item data, scoring and trace format; preparing the virtual machine seed (`env pull macos`, `env up macos`) and checking the environment (`doctor --suite macos`).

**Not included**

- Scored macOS runs: `run` refuses the macOS suite.
- Screenshot observations.
- Evaluation of agents over the network and of finished products.

**Compared with the paper**

- The scorer applies the general rules of the paper's review stage, and counts insufficient evidence against the result. It does not contain conclusions a person reached about single trials. Effects on the published numbers are in [docs/scoring.md](docs/scoring.md#how-results-relate-to-the-papers-tables).
- The shop's start page has no "New products" block. See [docs/environments/web.md](docs/environments/web.md#things-to-know).

Known gaps are listed in the [roadmap](docs/roadmap.md#known-gaps).
