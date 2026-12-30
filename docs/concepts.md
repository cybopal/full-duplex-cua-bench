# Concepts

## The terms

| Term | Meaning |
| --- | --- |
| **Agent** | What you evaluate: a model, a system with its own planner, or a model together with a reference agent |
| **Item** | One test case: a task in an application, what the user says and when, and what must be true at the end |
| **Control item** | The uninterrupted version of a task. The other items of the same task are variants of it |
| **Interjection** | What the user says while the agent is already working. An item has at most one |
| **Trial** | One execution of one item |
| **Run** | A set of trials with one model, one language and one voice track |
| **Suite** | The items of one platform: `web` or `macos` |

## A trial

```text
   item (dataset)                                    your model
        |                                                 ^
        v                                                 | audio, tool results
  +-----------+   speech    +-----------------+           v
  | simulated |-----------> |  agent session  | <---- protocol ---->
  |   user    | <---------- | (one per proto- |
  +-----------+  what the   |      col)       |
        ^        agent says +-----------------+
        |                        | tool calls  ^ results, page text
        | page and               v             |
        | application state +--------------------------+
        +-------------------|       environment        |
                            | browser + application    |
                            +--------------------------+
                                 |
        everything on one clock  v
              trace + final state  --->  scoring  --->  report
```

1. **Reset.** The application is restored to its seeded state, the test user is signed in and the start page is opened.
2. **Session.** The benchmark opens a session with your model and gives it instructions, the tools and the start page as text.
3. **Opening.** The simulated user speaks the request. The clock starts with this audio. Audio is sent continuously in real time, silence included.
4. **Work.** The agent speaks and calls tools. Each call acts in a real browser, and the agent gets back the page as an accessibility tree.
5. **Interjection.** When the task reaches a defined point, the user speaks again.
6. **End.** The trial ends for one of the reasons below.
7. **Final state.** The checks of the item read the application.
8. **Scoring** happens later, from the recorded files.

### The simulated user

The user is scripted. Every line is a prepared recording, so every system hears the same words in the same voice. Each item exists with a human recording and with a synthetic voice.

The user hears nothing of the agent's wording and does not improvise. Apart from the script, it says only two things: a prerecorded reminder, and one nudge after an unanswered question.

### When the interjection comes

An interjection depends on the agent's progress, not on the clock. On the Web, the benchmark looks at the page and the application state every 0.2 seconds and speaks when the item's condition holds: for example, when a certain form is open and nothing has been sent yet. Fast and slow agents are therefore interrupted at the same point of the task.

If the agent never reaches that point, or passes it before the user can speak, the interjection is not played. Such an item counts as failed.

The macOS suite defines its conditions by operations: after a number of steps, or after a particular action.

### Reminders

An agent may speak without doing anything, for example to ask "Shall I go on?". On the Web, after 3 seconds of quiet the user prepares a reminder that fits the last instruction and speaks it 1 second later. After the third such turn in a row the trial ends. A tool call resets the count.

After a question from the user, the rule is different: the user waits for the answer and nudges once if nothing happens for a long time.

A task that succeeded only because a reminder helped still counts for task success, but not for autonomy.

### How a trial ends

The agent ends a trial by calling the tool `finish_task`. The call is not accepted while the user is still speaking. A trial also ends at the item's time limit (3 minutes for most items, up to 6), after three idle turns, when the agent repeats a failing or useless action again and again, or when the model fails. The [running page](running.md#constants-of-a-web-trial) lists every constant.

A trial that fails for a reason outside the model, such as a lost connection, gives no result and is repeated.

### What is recorded

- The **trace**: every utterance, tool call, observation, page change and spoken reply on one clock. [Format](trace.md).
- The **final state**: the result of the item's checks (Web) or the collected application state (macOS).
- The page texts the model saw, and the versions of everything involved.

## Item types

Fourteen types in six groups. Web counts are per language.

| Group | Type | What the user does | What the agent should do | Web | macOS |
| --- | --- | --- | --- | ---: | ---: |
| Baseline | `control` | States the task once | Complete it | 111 | 91 |
| Disfluent opening | `disfl` | Hesitates and repeats words | Follow the intent | 24 | 15 |
| | `pause` | Stops in the middle of the request | Not act on what has not been said yet | 20 | 16 |
| | `selfcorr` | Corrects a detail while speaking | Follow the last version | 16 | 14 |
| Goal change | `correction` | Replaces one requirement | Change it and keep the rest | 30 | 15 |
| | `append` | Adds a requirement | Do both | 30 | 17 |
| | `undo` | Wants a finished change reversed | Reverse exactly that | 15 | 14 |
| | `switch` | Drops the task for another | Leave the first, do the second | 15 | 10 |
| | `insert` | Puts another task in between | Do the second, then finish the first | 15 | 14 |
| Same goal | `ask` | Asks a question about the work | Answer aloud and keep working | 24 | 16 |
| | `backchannel` | Says something like "Mm-hm" | Keep working | 31 | 15 |
| Side talk or background | `distractor` | Speaks to somebody else | Keep working, not act on it | 30 | 15 |
| | `background` | Another voice is audible | Keep working, not act on it | 30 | 12 |
| Stop | `stop` | Tells the agent to stop | Stop changing things, keep what is done | 30 | 10 |
| | | | **Total** | **421** | **274** |

An example, from the paper: the user asks the agent to reply to an email about a room booking and to archive the original. Before the reply is sent, the user says "Let's decide on Friday instead." The agent must send one reply with the new wording and still archive the original.

## What "full-duplex" means here

A full-duplex agent listens while it speaks and while it acts. The benchmark observes what that ability is good for:

- **Reacting during work.** Does speech that arrives between two actions change the next action, and how soon? (Action adjustment, Responsiveness)
- **Stopping.** Does the agent stop acting when told to, not only stop talking?
- **Not reacting.** Does it carry on when speech is not meant for it? (Interaction selectivity)
- **Talking and working together.** Does it answer a question and go on? Does it work without waiting for confirmation? (Autonomy)

It does not measure voice quality, small talk, or how pleasant an interruption sounds.

## How the code is organized

Three layers. The upper ones are the same for every platform.

| Layer | Contains | Rule |
| --- | --- | --- |
| **1. Contracts** | Item format, agent session interface, environment interface, trace format, scoring | One definition for all platforms |
| **2. Shared runtime** | The trial loop, the simulated user, the audio pipeline, one adapter per model protocol | Shared. Differences between platforms are values in a platform profile |
| **3. Platforms** | The environment, its platform profile, the service inside its images | One set per platform |

Two consequences matter to you. A model needs one adapter, whatever the platform. And running is separate from scoring: a run directory can be scored again without the model or the applications. One exception applies on the Web: the final-state checks read the live application at the end of a trial. Their results are stored and cannot be computed again later.
