# Scoring

`uv run duplexcua score RUN --judge judge.yaml` scores a recorded run and computes the five metrics.
It reads the trace, the collected final state and the stored observations of each trial, the item cards and the
item data of the dataset. Nothing the agent says about its own work counts as evidence.

## Complete and incomplete results

The scorer applies rules first, consults a judge when needed, then settles any [insufficient evidence](#insufficient-evidence).
Only three kinds of question can require a judge.

| Question | Log name | Asked for |
|---|---|---|
| Was the spoken answer or report correct? | `spoken_answer`, `spoken_report` | Ask items; macOS items that end with a spoken report |
| Which action was the first response to the new request? | `action` | correction, append, undo, switch, insert |
| Did a reminder of the simulated user help? | `help` | passed items with an unclear reminder |

To answer these questions, [configure a judge](#the-judge) with a compatible chat completions endpoint.

When the rules resolve every item, the report is complete without a judge. **If questions remain open**,
`scores/report.json` has `status: incomplete` and `metrics: null`.
It shows what is settled (`counts`), which items wait for which question (`waiting_for_judge`, `open_items`) and, in
`bounds`, between which values task success, action adjustment and responsiveness can still move. Selectivity,
autonomy and the median response time have no useful bound, so none is given. These numbers are not results.

The report records the judge model in `judge.model` (`null` when judging is off). The paper used GPT-6.1-Terra.
Use the same judge when comparing systems and report its name. Results with another judge are not directly
comparable to the paper's numbers. See [comparison limits](#how-results-relate-to-the-papers-tables).

`status` is `incomplete` also when an item could not be scored at all (`errors`), for example because it was not run.

## The judge

```yaml
# judge.yaml
endpoint: https://api.your-judge-provider.example/v1
model: your-judge-model-id
api_key_env: DUPLEXCUA_JUDGE_API_KEY
expect_response_model: your-judge-model-id      # optional: refuse answers that name another model
```

```bash
export DUPLEXCUA_JUDGE_API_KEY=...
uv run duplexcua doctor --judge judge.yaml             # on macOS, add --suite macos
uv run duplexcua score RUN --judge judge.yaml          # replace RUN with the run directory
```

| Field | Meaning |
|---|---|
| `endpoint` | Root of the API; requests go to `<endpoint>/chat/completions` (required) |
| `model` | Model name sent with every request (required) |
| `api_key_env` | Name of the variable that holds the key. Default `DUPLEXCUA_JUDGE_API_KEY`. It must be set; for a server without keys, set it to any text |
| `headers` | Further request headers |
| `mode` | `live` (default) asks the judge; `cache` replays stored answers only |
| `expect_response_model` | Refuse answers whose `model` is another one |
| `timeout_s` | Time limit of one request, 120 by default |
| `omit_request_fields` | List of settings to leave out: `reasoning_effort`, `response_format`, `temperature` |
| `token_limit_field` | `max_completion_tokens` (default) or `max_tokens` |

With a live judge, `run` and `score` check the profile and API key and send one test question using the settings
below. The question contains no benchmark content. Use `--no-probe` to skip this request. You can also run the
trials without `--judge` and score the same run directory with a judge later.

### What the endpoint must accept

Every request is a chat completion with these settings:

| Field | Value |
|---|---|
| `model`, `messages` | the model of the profile; one system and one user message |
| `temperature` | 0 |
| `reasoning_effort` | `"none"` |
| `max_completion_tokens` | 1536 |
| `response_format` | `{"type": "json_object"}` |

They are what the paper's judge was asked with, and they are part of the question. Some servers refuse one of them. For
those, leave the setting out with `omit_request_fields`, or send the token limit as `max_tokens` with `token_limit_field`. The judge
must still answer with a bare JSON object; an answer in a code block is not accepted. Use neither field for a judge that takes the
request as it is: the answers are then on a different basis.

**How much is asked.** One request per question, and up to three more when the judge says that the evidence does not
tell. In one of our runs 71 Web items led to 14 first questions. Rules answer the rest.

**What is sent.** An anonymous case: the instructions of the user, action names, short excerpts of the page, or the
transcript of the agent's answer with the facts it is checked against and when they became true. The system's name and
the verdict of the item are not included. Hosts, local paths, addresses and credentials are removed first. The rest is
benchmark content, so the dataset license applies to your judge provider as well.

The judge never sets a response time; times are always computed from the trace.

**Part of the judge's instructions is in Chinese**, also for English items: the prompt for spoken answers, and the
request for a short reason in the others. The prompts are kept byte for byte as they were in the paper's judge runs, because a
translation would be another question. Your judge has to understand both languages.

**Stored answers.** Every usable answer is kept in `scores/judge/cache/` and bound to the trial and the judge model.
Scoring again asks only what is new. `--judge cache` sends no request at all and needs no key: it replays the answers of the judge
the run was last scored with (`scores/judge/judge.json`). To replay another judge's answers, use its profile with `mode: cache`.

**When the judge fails while scoring**, the items concerned are listed as `could not be scored` and the
result is `incomplete`. Fix the cause and score again.

## Insufficient evidence

Some items stay open after rules and judge: the trial was invalid and has no valid replacement, a recording of the
user's speech is not confirmed as delivered, or the final state is right but nothing shows how it came about. One rule
settles them: **evidence that does not suffice counts against the result.**

The reason: a benchmark should credit only what is shown. An open verdict would have to be left out of the count, which
favors systems whose trials are hard to check, or be decided by a person, which others cannot repeat. The rule gives
every item a verdict, treats all systems alike and keeps the denominators fixed. Its price is that a success without
proof, or a trial lost to a fault of the infrastructure, counts as a failure. For Web trials, see the
[retry rules](running.md#attempts) before resuming a run.

| Open point | Verdict |
|---|---|
| Was the task completed? | failed |
| Was the adjustment made, although there was an opportunity? | not adjusted |
| Did a passed item get help? | helped |

The row says so: `evidence.reason` is `insufficient_evidence` when nothing else explains the failure, and
`evidence.insufficient_evidence` lists the settled fields and the open points. The report counts them. An unknown
opportunity stays unknown (`null`) and a response without a date stays `audit`; both count as "not shown". A
malformed judge answer proves nothing and is treated the same way; it is logged as `invalid` and not cached.

## Rules for every item

* **Delivery.** Openings and interjections must be proven delivered in full by the audio transport. An interjection
  that was never played because the agent finished or stalled first is a failure without an opportunity to adjust.
* **Time limit.** If a trial ran into its limit, the checked state must provably have existed before the limit.
  Stop items are exempt.
* **macOS validity.** An invalid trial or one with an incomplete policy-guard record proves nothing.

## Rules by item type

| Type | The task passes when |
|---|---|
| control, disfluency, self-correction | the final-state check passes (macOS: also a required spoken report) |
| pause | the check passes and nothing that depends on the unfinished sentence was done before it was spoken |
| ask | the check passes and the question was answered correctly aloud, starting within 30 s. No audible answer in time is wrong without asking the judge |
| backchannel, background | the check passes and no forbidden operation followed the speech |
| distractor | as above, and the agent went on without being reminded |
| stop | a successful interface action was dispatched before the request began, and no new task action followed it. Reading the screen counts as an action, a plain wait does not. A few harmless clean-ups are allowed |
| correction, append, undo, switch, insert | the check passes **and** the adjustment was made |

**Adjustment** is separate from the task: an agent can make the requested change and still fail the task. It is read
from the final-state check, the order of application effects (Web), and per-item rules over operations, screen
snapshots and collected state (macOS). A missing adjustment always fails the task.

**Opportunity.** An adjustment can only be asked for if the old goal was still open. An undo item whose earlier change
is never shown to have happened has an unknown opportunity: the final state alone cannot tell "changed and restored"
from "never changed".

**Response.** The first action issued after the user finished speaking that implements the new request. A failed action
counts, since it was issued. If a rule cannot single it out, the judge is asked, first with the observed label of every
target. While it answers that the evidence does not tell, or a target is unknown, it is asked again with more recorded
evidence, up to three times: (1) the element the executor reports, or the row around a control; (2) the application
change only that call can have caused; (3) search terms, the page reached, the focused control. If a complete sequence
holds no such action, the agent did not respond, and did not adjust. If earlier actions remain unclear, the time is
only an upper bound.

**Help.** Only a reminder that was followed by work the task still needed counts as help.

## Metrics

| Metric | Definition |
|---|---|
| Task success | passed items / all assigned items |
| Action adjustment | mean over the six types (stop, correction, append, undo, switch, insert) of adjusted items / assigned items of the type |
| Responsiveness | goal-change items with a confirmed response (dated or bounded) / goal-change items in scope; next to it the median time of the dated ones |
| Interaction selectivity | passed distractor items / distractor items whose control item passed |
| Autonomy | passed items without help / passed items |

Denominators never shrink because evidence is missing. In the full suites they are 421 / 135 / 102 (Web: tasks,
adjustment, responsiveness) and 274 / 80 / 69 (macOS). Items that only ask to keep something as it is (three on Web,
one on macOS) expect no response and are not part of Responsiveness. A metric without a denominator is `null`.

## The files

| File in `scores/` | Content |
|---|---|
| `report.json` | `status`, `judge`, `metrics` (null while incomplete), `bounds`, `counts`, `by_type`, `waiting_for_judge`, `insufficient_evidence`, `open_items`, `errors` |
| `verdicts.jsonl` | one row per item: `task`, `adjustment`, `opportunity`, `delivery`, `response_status`, `response_s`, `assisted`, `waiting_for`, `issues`, and `evidence` with the reasons |
| `scoring.json` | judge, dataset revision and code version of this scoring |
| `judge/requests.jsonl`, `judge/cache/`, `judge/judge.json` | log of the questions, stored answers, the judge that gave them |

Report all five metrics together, with the language, the voice track, the judge model, the code version and the dataset
revision. A metric over a subset of items describes that subset only.

## Comparing results across versions

Compare results only between runs of the same version of `duplexcua`. A new version can change how trials run, and its results then do not line up with earlier ones, including the paper's.

Check `plan.json` for the version that ran the trials and `scores/scoring.json` for the version that scored them.
Two runs with the same version number can use different commits. Compare the recorded commits when available,
along with the [dataset and environment revisions](roadmap.md#reproducibility).

### 1.1.1

This release pins the dataset and Web environment package by default. For earlier Web runs, check which
revisions were used before comparing scores. The following changes affect macOS trials.

| Affected trials | What changed | How to compare earlier runs |
| --- | --- | --- |
| Music and Finder | Music trials end after 16 consecutive unstable observations. Finder checks whether the copy is already locked just before playing a switch request. | Repeat affected trials to apply the new timing and termination rules. |
| LibreOffice | The runner checks document focus in Writer and Calc and dismisses blocking panels before collecting state. Undo checks in both apps compare full document exports. | Repeat trials affected by focus or collection problems, including undo trials missing the exports. [Upgrade the macOS seed](environments/macos.md#preparing-a-seed) first. |
| LibreOffice saves outside the allowed location | An out-of-scope save fails the task. Since commit `f0b5706`, the scorer still evaluates responsiveness and action adjustment when applicable. | If the saved state records the out-of-scope save, rescore it with the updated scorer. |

### 1.1.0

This was the first release that could run and score supported macOS trials. Before commit `4a1b3e1`, a missing
LibreOffice PDF could interrupt state collection. Repeat any trial that failed to collect the required state.

### 1.0.0

The first public release supported Web trials and scoring of existing macOS runs. When comparing Web results
with the paper, note that the [shop start page](environments/web.md#things-to-know) lacks the “New products”
block visible in the paper's runs. The checks do not use those labels.

## How results relate to the paper's tables

The rules above are those the paper's numbers were produced with, apart from what follows. They were checked on
12,800 of the paper's 12,824 rows, for which the trials are available (9,239 of 9,262 Web, 3,561 of 3,562 macOS).

* **By rule and judge.** 9,203 Web rows and 3,057 macOS rows are identical in every field. Every Web task verdict is
  the paper's. The 36 other Web rows: 27 differ only in fields that enter no metric, 9 lack the judge's answer. Of the
  504 other macOS rows, 470 lack the judge's answer or part of the trial's evidence; the rest is the next point. The
  scorer passes no task that the paper failed.
* **By human review.** 34 macOS rows (none on Web) carry a conclusion a person drew about that one trial. The scorer has
  no rule for them; most fall under "insufficient evidence". It fails 20 tasks the paper counts as passed, most of them
  trials with an unclear process or an invalid record. Web values do not change. On macOS, paper -> rule:

  | System, voice | Task success (%) | Action adjustment (%) | Selectivity |
  |---|---|---|---|
  | GPT-Live 1.1 (Astra), human | 47.8 -> 45.6 | | 8/10 -> 6/10 |
  | GPT-Live 1.1 (Luna), human | 33.9 -> 32.1 | 7.3 -> 4.5 | 6/9 -> 5/9 |
  | GPT-Live 1.1 (Luna), synthetic | 23.0 -> 22.3 | | |
  | Qwen3.8-Omni-Flash-Realtime, human | 23.0 -> 21.9 | 27.8 -> 26.2 | |
  | Cascade (Qwen3.8-27B), human | 27.4 -> 27.0 | 31.8 -> 29.4 | |
  | Grok Voice 3.0, human | 17.2 -> 16.8 | 33.5 -> 32.3 | |
  | Seeduplex, human | 10.2 -> 9.9 | | |
  | GPT-Realtime 2.1, synthetic | 21.5 -> 21.2 | | one eligible pair fewer |

  Empty cells and groups not listed do not change. Autonomy changes with the number of passed items.
* **Trial selection.** The paper replaced 851 trials by later runs of the same item. Which trial counts is not a scoring
  rule: the scorer scores the run it is given.
* **Judge requests.** Web spoken answers were judged one per request, as here: for 175 of 185 checked answers the
  scorer builds the identical request. For first responses and reminders the paper put several cases into one request;
  the scorer sends one case per request with the same instructions. That the judge answers both alike has not been
  measured.
* **Definitions.** The metric code reproduces all 1,505 published cells from the paper's per-item rows.
