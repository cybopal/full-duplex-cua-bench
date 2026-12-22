# License scope

**This repository contains code and its documentation, under the [Apache License 2.0](LICENSE).** You may use it for any purpose the license allows, including commercially and apart from the benchmark.

**The benchmark data is not in this repository.** Tasks, scripts, expected results, recordings, synthetic speech and annotations are in the dataset [`cybopal/full-duplex-cua-bench`](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench) on Hugging Face. They are licensed separately, under the CyboPal Benchmark Evaluation License, version 1.1, that accompanies the dataset. It permits evaluation. It forbids training on the data and redistributing it. [docs/data.md](docs/data.md#license-in-plain-words) has a summary; the license text decides.

| Material | Where | Terms |
| --- | --- | --- |
| Runtime, model adapters, reference agents, scoring, command line, tests | this repository | Apache-2.0 |
| Environment service and package build tool | this repository, `env-images/` | Apache-2.0 |
| Documentation, example profiles | this repository | Apache-2.0 |
| The paper and its figures, including `docs/overview.svg` and `docs/overview.pdf` | shown here, taken from the paper | their own terms, not Apache-2.0 |
| Benchmark data | Hugging Face dataset | CyboPal Benchmark Evaluation License 1.1 |
| Application images | Hugging Face environment package | each application's own license, listed in the package |
| Seeded content inside the application images | environment package | CyboPal Benchmark Evaluation License 1.1, as far as it is benchmark content |

## How the two licenses meet

- `duplexcua fetch` downloads the dataset from its official source with your own account, after you have accepted its terms. The code does not contain or pass on any data.
- Item ids, such as `mail-01-A-correction`, appear in the code and documentation. They carry no task content and may be used freely.
- The documentation paraphrases or quotes a few short examples that are published in the paper.
- **Run directories** contain task texts, page texts and transcripts. The dataset license applies to them, not Apache-2.0. Do not publish them.
- A fork or a product built on this code does not include the data. Everybody who runs the benchmark needs access of their own.

## What no license here grants

Names, logos and marks of the applications, models and services belong to their owners. Their use here identifies what was used and does not imply endorsement. Hosted services have their own terms. See the [third-party notices](THIRD_PARTY_NOTICES.md).

Questions and additional permissions: [lab@cybopal.com](mailto:lab@cybopal.com).
