# Contributing

## Do not post benchmark content

Issues, pull requests and discussions are public, and public text ends up in training data. Please leave out:

- what the user says in an item, and expected values;
- page texts, transcripts of the agent and screenshots of a trial;
- traces and run directories, also as attachments;
- recordings;
- API keys and internal addresses.

You may post item ids, item types, metrics, error messages, versions and configuration without secrets. If a problem cannot be explained without content, write to [lab@cybopal.com](mailto:lab@cybopal.com) instead.

## Report a problem

A useful report has:

1. the output of `duplexcua --version`;
2. the dataset revision, and the lock digest that `duplexcua env status web` prints;
3. the output of `duplexcua doctor`, without `--model` if your address is private;
4. the command you ran, and the protocol;
5. for a trial: the item id, `end_reason`, or `kind`, `stage` and `reasons` from `failure.json`. Read them before you post: a message from your provider can contain account details;
6. for an `internal error`: the stack trace from `duplexcua --debug ...`.

**If you think a verdict is wrong,** give the item id, the fields `task`, `adjustment`, `response_status` and `issues` of its row in `verdicts.jsonl`, and one sentence on what you expected. Describe the reason in your own words. Send the evidence by email if it is needed.

**If you think an item is wrong,** use email.

Report security problems by email, not in an issue.

## Change the code

Install Git and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12 --extra cascade --extra test
uv run pytest tests
```

The tests use invented tasks and scripted servers. They need no dataset, no Docker and no model account.

Rules for a pull request:

- **No benchmark content in the code**, tests and documentation included. Values that belong to one item are data. Invent your own examples.
- **Say when results can change.** A change to the simulated user, the platform profile, a check, a rule or a prompt changes what is measured. Keep such a change separate from others and explain its effect. It needs a new version and a line in the [changelog](CHANGELOG.md).
- **Judge requests are part of the definition.** Do not change the wording of a judge prompt in passing.
- **Add a test** for what you change.
- No secrets in code, examples and test data. Example addresses end in `.example`.

## Add a protocol

This is the most useful contribution. [Extending](docs/extending.md#add-a-protocol) describes the interface. A pull request should contain the adapter, an example profile, a page under `docs/protocols/` and a test against a scripted server. Tell us which service or server you tried it with, and on which items.

For larger plans, such as a new platform, please open an issue first.

## License

Contributions to this repository are accepted under [Apache-2.0](LICENSE). Contribute only what you have the right to license this way.
