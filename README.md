# Swarm

Several AI models work on one task as a team. They elect their own leader, the leader splits up the work, and the others do it and check the result. You watch it happen on a live page in your browser.

Built by Avani Singh.

## Run it

You need Python 3.9 or newer. There is nothing to install.

```
python3 swarm_web.py
```

The page opens in your browser. Press **Try with fake agents** to see how it works without any keys. The fake agents only give placeholder answers.

To use real models, open **Models** on the page, choose a provider, paste your API key and press **Find models**. You can also copy `.env.example` to `.env` and fill in your keys there. You need at least two working agents.

## How it works

1. **Pitch.** Every agent says how it would split the task and what could go wrong, and rates the difficulty from 1 to 5.
2. **Vote.** Names are hidden. Each agent scores the other pitches on fit, plan and risks. Its scores become 10 points to share out, so a harsh judge counts the same as a generous one.
3. **Plan and work.** The leader hands out the parts. If an agent fails, another takes over. If the leader fails, the runner-up steps in.
4. **Review.** On harder tasks the leader can send work back once or twice.
5. **Check.** Other agents criticise the draft and the leader corrects it. Slow agents that arrive late join here.

Agents don't do their own arithmetic. They write sums, and `calculator.py` works them out.

## Modes

| Mode | Waits for slow agents | Leader can send work back |
|---|---|---|
| Auto | About 15 seconds for easy tasks, up to a minute for harder ones | 0 to 2 times |
| Fast | Starts with the first 3 | Never |
| Careful | Up to 3 minutes | Up to 2 times |

## Files

| File | What it does |
|---|---|
| `swarm_web.py` | The live page, voting, modes and model finder |
| `swarm.py` | The core flow. Also runs in a terminal with a simpler vote: `python3 swarm.py --demo "any task"` |
| `calculator.py` | Works out the sums agents write |
| `pick_models.py` | Lets you choose models in a terminal |
| `agents.json` | The list of agents |

## Limits

- Agents can't search the web. Check any fact, figure or source before using it.
- The vote picks a coordinator. It doesn't prove an answer is right.
- Free API plans have limits, so agents are sometimes busy.

## Keys

Keys are stored only in `.env`, which Git ignores. The page runs only on your own computer. Never commit `.env`.
