# Swarm

Several AI models work on one task as a team. They elect their own leader, the leader splits up the work, and the others do it and check the result. You watch it happen on a live page in your browser.

Built by Avani Singh.

## Run it

You need Python 3.9 or newer. There is nothing to install.

```
python3 swarm_web.py
```

The page opens in your browser. Press **Try a free demo** to see how it works without any keys. The demo agents only give placeholder answers.

To use real models, open **Models** on the page, choose a provider, paste your API key and press **Find models**. You can also copy `.env.example` to `.env` and fill in your keys there. You need at least two working agents.

## How it works

Greetings and one-line questions get a direct answer from one model. For anything else:

1. **Pitch.** Every agent says how it would split the task and what could go wrong, and rates the difficulty from 1 to 5.
2. **Vote.** Names are hidden. Each agent scores the other pitches on fit, plan and risks. Its scores become 10 points to share out, so a harsh judge counts the same as a generous one.
3. **Plan and work.** The leader hands out the parts. If an agent fails, another takes over. If the leader fails, the runner-up steps in.
4. **Review.** On harder tasks the leader can send work back once or twice.
5. **Check.** Other agents criticise the draft and the leader corrects it.
6. **Second check.** Slow models can't be leader, but they are always used. If they missed the draft, they go through the finished answer in detail while you read it. If they find a real problem, the leader fixes it.

Agents don't do their own arithmetic. They write sums, and `calculator.py` works them out.

After each answer you get three suggested follow-up questions, or you can type your own. The models remember the last few answers.

## Modes

| Mode | Before the vote | Leader can send work back |
|---|---|---|
| Auto | Waits about 12 seconds on easy tasks, 40 on harder ones | 0 to 2 times |
| Fast | Starts with the first 3 models | Never |
| Careful | Waits up to 75 seconds | 1 or 2 times |

## Put it on Vercel

Import the repository on Vercel and press Deploy. There are no settings or keys to add.

On the hosted site every visitor uses their own API key. It is saved in their browser, sent through the site to the provider when they run a task, and not stored by the site. Vercel stops a run after 5 minutes.

## Files

| File | What it does |
|---|---|
| `swarm_web.py` | The live page, voting, modes and model finder |
| `swarm.py` | The core flow. Also runs in a terminal with a simpler vote: `python3 swarm.py --demo "any task"` |
| `calculator.py` | Works out the sums agents write |
| `pick_models.py` | Lets you choose models in a terminal |
| `agents.json` | The list of agents |
| `api/index.py`, `vercel.json` | Settings for the hosted site |

## Limits

- Agents can't search the web. Check any fact, figure or source before using it.
- The vote picks a coordinator. It doesn't prove an answer is right.
- Free API plans have limits, so agents are sometimes busy.

## Keys

On your own computer, keys are stored only in `.env`, which Git ignores. Never commit `.env`.
