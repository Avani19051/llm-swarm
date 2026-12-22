"""
Mini-agent swarm: several LLM APIs elect a leader, the leader delegates, the rest work.

  python swarm.py --demo "any task"     fake agents, no keys, no cost
  python swarm.py "your real task"      uses agents.json and .env

Needs Python 3.9+ and nothing else. Every provider must offer an
OpenAI-compatible /chat/completions endpoint (most do).
"""
import argparse
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from calculator import calc_ask

MAX_CALLS = 100     # hard stop on total API calls per run, to protect your credits
MAX_REVIEWS = 2     # how many times the leader may send work back
MAX_TOKENS = 4000   # per reply


class BudgetExceeded(Exception):
    pass


class AgentFailed(Exception):
    pass


class Run:
    """Shared state: call counter and transcript."""

    def __init__(self, max_calls):
        self.max_calls = max_calls
        self.calls = 0
        self.lock = threading.Lock()
        self.dir = Path("runs") / time.strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)

    def count_call(self):
        with self.lock:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"Stopped: reached {self.max_calls} API calls")
            self.calls += 1

    def log(self, who, stage, text):
        with self.lock:
            print(f"[{stage}] {who}: {' '.join(text.split())[:160]}")
            with open(self.dir / "transcript.md", "a", encoding="utf-8") as f:
                f.write(f"## {stage}: {who}\n\n{text}\n\n")


# ---------- agents ----------

class Agent:
    def __init__(self, cfg, run):
        self.name, self.model, self.run = cfg["name"], cfg["model"], run
        self.url = cfg["base_url"].rstrip("/") + "/chat/completions"
        self.key = os.environ.get(cfg["key_env"], "")
        self.token_param = cfg.get("token_param", "max_tokens")
        if not self.key:
            raise AgentFailed(f"{cfg['key_env']} is not set")

    def ask(self, system, user):
        body = json.dumps({
            "model": self.model,
            self.token_param: MAX_TOKENS,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }).encode()
        error = "unknown error"
        for attempt in range(5):
            self.run.count_call()
            req = urllib.request.Request(self.url, body, {
                "Authorization": f"Bearer {self.key}",
                "Content-Type": "application/json",
                "User-Agent": "mini-swarm/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    choice = json.load(r)["choices"][0]
                text = choice["message"]["content"]
                if choice.get("finish_reason") == "length":
                    print(f"  ! {self.name}'s reply was cut short")
                if text:
                    return text
                error = "empty reply"
                if choice.get("finish_reason") == "length":
                    break  # used up its limit thinking: let another agent try
            except urllib.error.HTTPError as e:
                error = f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}"
                if e.code == 413 and json.loads(body)[self.token_param] > 2000:  # too big for this provider: ask for a shorter reply
                    data = json.loads(body)
                    data[self.token_param] //= 2
                    body = json.dumps(data).encode()
                elif e.code != 429 and e.code < 500:
                    break  # bad key or bad model name: retrying won't help
            except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
                error = repr(e)
            if attempt < 4:
                wait = 4 * 2 ** attempt
                print(f"  ... {self.name} is busy, retrying in {wait}s")
                time.sleep(wait)
        raise AgentFailed(f"{self.name}: {error}")


class DemoAgent:
    """Pretends to be an LLM so you can watch the flow for free."""

    def __init__(self, name, run):
        self.name, self.run, self.reviews = name, run, 0

    def ask(self, system, user):
        self.run.count_call()
        time.sleep(0.2)
        if "STAGE: PITCH" in system:
            return f"I should lead because I plan carefully. (demo pitch {len(self.name)})"
        if "STAGE: VOTE" in system:
            options = re.findall(r"^Candidate (\w+):", user, re.M)
            return json.dumps({"vote": options[0], "reason": "clearest pitch"})
        if "STAGE: PLAN" in system:
            workers = re.search(r"WORKERS: (.*)", user).group(1).split(", ")
            return json.dumps({"subtasks": [
                {"id": "1", "worker": workers[0], "task": "Research", "depends_on": []},
                {"id": "2", "worker": workers[-1], "task": "Draft", "depends_on": ["1"]}]})
        if "STAGE: REVIEW" in system:
            self.reviews += 1
            return json.dumps({"redo": [{"id": "2", "feedback": "Add an example"}]
                               if self.reviews == 1 else []})
        if "STAGE: FINAL" in system:
            return "Demo final answer, merged from all subtasks."
        return f"Demo work by {self.name}" + (" (revised)" if "FEEDBACK" in user else "")


# ---------- helpers ----------

def parse_json(text):
    """Find the first JSON object in a reply, even inside prose or code fences."""
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = decoder.raw_decode(text[m.start():])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    raise ValueError("no JSON object in reply")


def ask_json(agent, system, user, check):
    """Ask for JSON; if it is malformed, say why and try once more."""
    prompt = user
    for _ in range(2):
        reply = agent.ask(system, prompt)
        try:
            return check(parse_json(reply))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            problem = e
            prompt = f"{user}\n\nYour last reply was invalid ({e}). Reply with only the JSON."
    raise AgentFailed(f"{agent.name}: bad JSON twice ({problem})")


def in_parallel(fn, items):
    """Run fn on every item at once. Failed items are reported and left out."""
    def safe(item):
        try:
            return item, fn(item)
        except AgentFailed as e:
            print(f"  ! {e}")
            return item, None
    with ThreadPoolExecutor(max(1, len(items))) as pool:
        return [(i, r) for i, r in pool.map(safe, items) if r is not None]


# ---------- the swarm ----------

def elect(agents, task, run):
    """Everyone pitches, then votes on anonymous pitches (not their own).
    Returns the working agents, most votes first."""
    pitches = in_parallel(lambda a: a.ask(
        "STAGE: PITCH. Several AI agents must choose one leader to plan and review "
        "the task. In under 100 words, say how you would split up this task and why "
        "you should lead. Do not name your model or company.", f"TASK: {task}"), agents)
    random.shuffle(pitches)  # fair order for voting and ties
    alive = [a for a, _ in pitches]
    if len(alive) < 2:
        raise SystemExit("Need at least 2 working agents. Check the errors above.")
    labels = {f"C{i + 1}": a for i, a in enumerate(alive)}
    for a, pitch in pitches:
        run.log(a.name, "pitch", pitch)

    def vote(agent):
        options = {l: p for (l, a), (_, p) in zip(labels.items(), pitches) if a is not agent}

        def check(d):
            if d["vote"] not in options:
                raise ValueError(f"vote must be one of {list(options)}")
            return d
        d = ask_json(agent,
                     "STAGE: VOTE. Pick the candidate with the best plan for the task. "
                     'Reply only with JSON: {"vote": "<label>", "reason": "<short>"}',
                     f"TASK: {task}\n\n" + "\n\n".join(
                         f"Candidate {l}: {p}" for l, p in options.items()), check)
        chosen = labels[d["vote"]]
        run.log(agent.name, "vote", f"{chosen.name} - {d.get('reason', '')}")
        return chosen.name

    tally = Counter(v for _, v in in_parallel(vote, alive))
    ranked = sorted(alive, key=lambda a: -tally[a.name])  # ties: order in agents.json
    run.log(ranked[0].name, "leader", f"elected, votes: {dict(tally)}")
    return ranked


def make_plan(leader, workers, task):
    names = [w.name for w in workers]

    def check(d):
        subs, seen = d["subtasks"], set()
        if len(subs) < 2:
            raise ValueError("give at least 2 subtasks")
        for s in subs:
            s["id"] = str(s["id"])
            s["depends_on"] = [str(x) for x in s.get("depends_on") or []]
            if s["id"] in seen:
                raise ValueError(f"duplicate id {s['id']}")
            if s["worker"] not in names:
                raise ValueError(f"worker must be one of {names}")
            if not set(s["depends_on"]) <= seen:
                raise ValueError("depends_on may only list earlier subtasks")
            if not s["task"]:
                raise ValueError("a subtask has no task text")
            seen.add(s["id"])
        return subs

    return ask_json(leader,
                    "STAGE: PLAN. You are the elected leader. Split the task into 2 to 6 "
                    "self-contained subtasks. Let them run in parallel where possible. "
                    'Reply only with JSON: {"subtasks": [{"id": "1", "worker": "<name>", '
                    '"task": "<instructions>", "depends_on": []}]}',
                    f"TASK: {task}\nWORKERS: {', '.join(names)}", check)


def do_subtask(sub, workers, task, results, run, feedback=""):
    """The assigned worker goes first; if its API fails, another takes over."""
    prompt = f"OVERALL TASK: {task}\n\nYOUR SUBTASK: {sub['task']}"
    for d in sub["depends_on"]:
        prompt += f"\n\nRESULT OF SUBTASK {d}:\n{results[d]}"
    if feedback:
        prompt += f"\n\nYOUR PREVIOUS VERSION:\n{results[sub['id']]}\n\nLEADER FEEDBACK: {feedback}"
    for w in sorted(workers, key=lambda w: w.name != sub["worker"]):
        try:
            out = calc_ask(w, "STAGE: WORK. You are a worker agent. Do only your subtask and "
                        "return the finished result, no commentary.", prompt)
            run.log(w.name, f"work {sub['id']}", out)
            return out
        except AgentFailed as e:
            print(f"  ! {e} - trying another worker")
    raise AgentFailed(f"no worker could finish subtask {sub['id']}")


def execute(plan, workers, task, run):
    results, todo = {}, list(plan)
    while todo:
        ready = [s for s in todo if set(s["depends_on"]) <= results.keys()]
        done = in_parallel(lambda s: do_subtask(s, workers, task, results, run), ready)
        if len(done) < len(ready):
            raise AgentFailed("a subtask failed on every worker")
        results.update({s["id"]: r for s, r in done})
        todo = [s for s in todo if s["id"] not in results]
    return results


def summary(plan, results):
    return "\n\n".join(f"SUBTASK {s['id']}: {s['task']}\nRESULT:\n{results[s['id']]}"
                       for s in plan)


def ask_first(agents, system, user):
    """Use the first agent that answers."""
    for a in agents:
        try:
            return calc_ask(a, system, user)
        except AgentFailed as e:
            print(f"  ! {e} - trying the next agent")
    raise AgentFailed("no agent could answer")


def review_json(*args):
    """An unreadable review must not throw away finished work."""
    try:
        return ask_json(*args)
    except AgentFailed as e:
        print(f"  ! {e}")
        return None


def lead(leader, workers, task, run):
    plan = make_plan(leader, workers, task)
    run.log(leader.name, "plan", json.dumps(plan, indent=2))
    results = execute(plan, workers, task, run)
    by_id = {s["id"]: s for s in plan}

    def check(d):
        redo = {str(r["id"]): str(r["feedback"]) for r in d["redo"]}
        if not redo.keys() <= by_id.keys():
            raise ValueError(f"id must be one of {list(by_id)}")
        return redo

    for _ in range(MAX_REVIEWS):
        redo = review_json(leader,
                        "STAGE: REVIEW. You are the leader. Send back only work with real "
                        'errors or gaps. Reply only with JSON: {"redo": [{"id": "1", '
                        '"feedback": "<what to fix>"}]}. Use an empty list to approve all.',
                        f"TASK: {task}\n\n{summary(plan, results)}", check)
        run.log(leader.name, "review", json.dumps(redo) if redo else "all approved" if redo == {} else "skipped, critics will check")
        if not redo:
            break
        fixed = in_parallel(lambda i: do_subtask(by_id[i], workers, task, results,
                                                 run, redo[i]), list(redo))
        results.update(dict(fixed))

    draft = ask_first([leader] + workers, "STAGE: FINAL. You are the leader. Merge the results into one "
                       "complete final answer for the user.",
                       f"TASK: {task}\n\n{summary(plan, results)}")
    run.log(leader.name, "draft", draft)
    notes = []
    try:
        notes = in_parallel(lambda w: w.ask(
            "STAGE: CRITIC. Find the 5 most serious problems in this draft. Redo the "
            "arithmetic. Look for parts that contradict each other, prices or targets that "
            "lose money or are unrealistic, facts stated without evidence, and anything the TASK asked for that is missing or dodged. Treat any named survey, study or source as invented unless the TASK supplied it. Quote each "
            "problem and give a fix. No praise.",
            f"TASK: {task}\n\nDRAFT:\n{draft}"),
            random.sample(workers, min(2, len(workers))))  # 2 critics keep it short
        for w, note in notes:
            run.log(w.name, "critic", note)
        if not notes:
            return draft
        return ask_first([leader] + workers,
            "STAGE: FINAL REVISION. You are the leader. Write for a person to read, never as JSON unless the TASK asks for it. Do exactly what the TASK asks: if it asks for one choice, pick one. Do not name surveys, studies or sources unless the TASK supplied them. Fix every valid criticism and "
            "return the complete corrected answer. End with a short list titled "
            "'Unverified assumptions'.",
            f"TASK: {task}\n\nDRAFT:\n{draft}\n\nCRITICISM:\n"
            + "\n\n".join(note for _, note in notes))
    except (AgentFailed, BudgetExceeded) as e:
        print(f"  ! critic round stopped ({e}); using the draft")
        return ("WARNING: this draft was NOT corrected. Known problems are at the end.\n\n"
                + draft + "\n\n# Uncorrected criticism\n\n"
                + "\n\n".join(note for _, note in notes))


def load_env(path=".env"):
    if Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("task")
    p.add_argument("--demo", action="store_true", help="fake agents, no keys needed")
    p.add_argument("--max-calls", type=int, default=MAX_CALLS)
    args = p.parse_args()
    run = Run(args.max_calls)

    agents = []
    if args.demo:
        agents = [DemoAgent(n, run) for n in ("Asha", "Bolt", "Cleo", "Dev")]
    else:
        load_env()
        for cfg in json.loads(Path("agents.json").read_text(encoding="utf-8")):
            try:
                agents.append(Agent(cfg, run))
            except AgentFailed as e:
                print(f"  ! skipping {cfg['name']}: {e}")
        if len({a.name for a in agents}) != len(agents):
            raise SystemExit("Agent names in agents.json must be unique.")
    if len(agents) < 2:
        raise SystemExit("Need at least 2 agents with keys set.")

    try:
        ranked = elect(agents, args.task, run)
        for leader in ranked:  # if the leader fails, the runner-up takes over
            try:
                final = lead(leader, [a for a in ranked if a is not leader], args.task, run)
                break
            except AgentFailed as e:
                print(f"  ! leader {leader.name} failed ({e}); next in line takes over")
        else:
            raise SystemExit("Every leader failed.")
    except BudgetExceeded as e:
        raise SystemExit(f"{e}. Partial work is in {run.dir / 'transcript.md'}")

    (run.dir / "final.md").write_text(final, encoding="utf-8")
    print(f"\n===== FINAL ({run.calls} API calls) =====\n{final}\n\nSaved in {run.dir}")


if __name__ == "__main__":
    main()
