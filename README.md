# Swarm

[![tests](https://github.com/Avani19051/llm-swarm/actions/workflows/tests.yml/badge.svg)](https://github.com/Avani19051/llm-swarm/actions/workflows/tests.yml)

**AI models that elect their own leader and work on a task as a team.**

[Try it live](https://llm-swarm.vercel.app). The demo is free and needs no key.

Give Swarm a task and several language models, such as Gemini and GPT-OSS, each pitch a plan. They vote for a leader without knowing whose plan is whose. The leader splits up the work, the others do it, and the result gets checked before you see it. You watch the vote and the work as they happen, and you can replay both.

![Demo agents as points of light. Beams carry each vote, the lowest scores go dark, and the winner turns gold and moves to the centre.](docs/vote.gif)

*A vote in the free demo. Demo agents give placeholder answers.*

## How it works

```mermaid
flowchart TD
    T[Your task] --> Q{Simple question?}
    Q -- Yes --> D[One model answers directly]
    Q -- No --> P[Every model pitches a plan]
    P --> V[Anonymous vote]
    V --> L[Leader splits up the work]
    L --> W[Workers do their parts]
    W --> R{Leader reviews}
    R -- Needs fixing --> W
    R -- Approved --> F[Leader writes a draft]
    F --> C[Other models check it]
    C --> A[Answer]
    P -. slow models .-> S[Second check]
    A --> S
    S -. real problem found .-> X[Leader corrects the answer]
```

1. **Pitch.** Each model says how it would split the task and what could go wrong, and rates the difficulty from 1 to 5.
2. **Vote.** Names are hidden, the order is shuffled and nobody can vote for themselves. Each model scores the other pitches on fit, plan and risks.
3. **Work.** The leader hands out the parts, and models work at the same time where they can.
4. **Review.** On harder tasks the leader can send work back.
5. **Check.** Other models look for mistakes in the draft, and the leader fixes them.
6. **Second check.** Slow models can't lead, but they aren't dropped. If they missed the draft, they go through the finished answer while you read it.
7. **Follow up.** Click one of three suggested questions or type your own. The models remember the last three answers.

## Design choices

| Problem | What Swarm does |
|---|---|
| Harsh judges would count for more than generous ones | Each voter's scores are turned into 10 points to share out |
| Voters could favour a famous name or the first option | Pitches are anonymous and shuffled |
| Language models get arithmetic wrong | Models write the sums and `calculator.py` works them out |
| Free APIs are often busy | Failed work moves to another model, and the runner-up replaces a failed leader |
| One slow model holds everyone up | The others start without it, and it joins later as a checker |
| "Hi" doesn't need a committee | One model answers simple messages directly |
| Runaway costs | Each run stops at 100 API calls |

## Modes

| Mode | Longest wait before the vote | Leader can send work back | Good for |
|---|---|---|---|
| **Auto** | 12 seconds if easy, 40 if harder | 0 to 2 times, by difficulty | Most tasks |
| **Fast** | Starts with the first 3 models | Never | Ideas and short answers |
| **Careful** | 25 seconds if easy, 75 if harder | 1 or 2 times | Calculations and detailed plans |

If fewer than three models have answered, Auto and Careful use the longer wait.

## Run it on your computer

You need Python 3.9 or newer. There is nothing to install.

```bash
git clone https://github.com/Avani19051/llm-swarm.git
cd llm-swarm
python3 swarm_web.py
```

The page opens in your browser. To use real models, open **Models**, choose a provider, paste your API key and press **Find models**. Swarm tests each model with a small question before adding it. You need at least two models.

Free plans: Google, Groq, Mistral, OpenRouter and NVIDIA. Paid: ChatGPT, Claude, DeepSeek and Grok, which need API credit. For these, Swarm adds one low-cost model unless you type a model name. You can also copy `.env.example` to `.env` and add your keys there.

To run it in the terminal without the page, using a simpler vote:

```bash
python3 swarm.py --demo "Plan a hackathon"
python3 swarm.py "Your task"
```

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

46 tests, no API calls and nothing to install. They cover the parts that are easy to get wrong:

| Area | What the tests check |
|---|---|
| Calculator | Sums, named results, commas, ₹ and ×, yes/no checks, and that code such as `__import__('os')` is refused, never run |
| Vote | Every judge shares out exactly 10 points, a harsh and a generous judge with the same view count the same, and nobody sees or scores their own pitch |
| Planning | Plans with unknown workers, a single subtask or a step that depends on a later one are sent back |
| Failover | A failed worker's subtask moves to another model, and subtasks run in order of what they depend on |
| Budget | A run stops at its call limit |

GitHub Actions runs them on Python 3.10 and 3.13 on every push.

## Does the team beat one model?

`eval/compare.py` answers this. It gives 20 tasks with one right number each (loan EMIs, break-even, mixtures, average speed and other multi-step problems with traps) to the full team and to a single model with the same calculator, then scores both against answers worked out in Python.

```bash
python3 eval/compare.py --demo               # check it works, no keys
python3 eval/compare.py                      # real run with your .env keys
python3 eval/compare.py --only emi,tank      # a few tasks at a time on free plans
```

It writes `eval/results.md`: right answers, API calls and seconds per task for each side.

## Put your own copy on Vercel

Import the repository on Vercel and press **Deploy**. There are no settings or keys to add. Vercel stops a run after 5 minutes.

## Your keys

- **On your computer:** keys are stored in `.env`, which Git ignores. The page can only be opened from that computer.
- **On the hosted site:** visitors use their own keys. A key is saved in the visitor's browser and sent through the site to the provider when they run a task. The site doesn't store it. Don't use it on a shared computer.
- **Visitor counts:** the hosted site uses Vercel Web Analytics to count visits, without cookies. The version on your computer doesn't.

## Limits

- The models can't search the web. Check facts, figures and sources before you use them.
- The vote chooses a coordinator. It doesn't prove the answer is right, and models can share the same mistake.
- `eval/compare.py` measures whether the team beats one model, but only on tasks with a single right number. Open-ended tasks such as plans are harder to score.
- Free API plans have limits, so models are sometimes busy.

## Files

| File | What it does |
|---|---|
| `swarm_web.py` | The page, voting, modes, second check, follow-ups and hosted version |
| `swarm.py` | The core flow: planning, work, review and checking |
| `calculator.py` | Works out the sums that models write, without running their text as code |
| `pick_models.py` | Lets you choose models in the terminal |
| `agents.json` | The list of models |
| `api/index.py`, `vercel.json` | Settings for Vercel |
| `tests/` | Unit tests, no API calls |
| `eval/` | Team vs single model: 20 scored tasks and the script that runs them |

Built with the Python standard library and plain HTML, CSS and JavaScript.

## What's next

- Run the comparison on more models and publish the results
- Score open-ended tasks, not only ones with a single right number
- Let models search the web and link to their sources

---

Made by [Avani Singh](https://github.com/Avani19051)
