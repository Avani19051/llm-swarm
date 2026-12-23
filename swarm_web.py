"""
Swarm, a live page for the mini-agent swarm. A project by Avani Singh.

    python3 swarm_web.py

Opens in your browser and runs only on this computer. Needs swarm.py,
calculator.py and agents.json (it also looks in ~/Downloads/simulation).
"""
import builtins
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

for folder in (Path(__file__).resolve().parent, Path.home() / "Downloads" / "simulation"):
    if (folder / "swarm.py").exists():
        os.chdir(folder)
        sys.path.insert(0, str(folder))
        break
else:
    raise SystemExit("Can't find swarm.py. Put swarm_web.py in the same folder as swarm.py.")

import calculator  # noqa: E402
import swarm  # noqa: E402

RUN_ID = re.compile(r"\d{8}-\d{6}")
HEADING = re.compile(r"^## (pitch|vote|leader|plan|work \S+|level|review|draft|critic|late|quick|recheck|revised): (.+)$", re.M)


class Job:
    """The run in progress and everything that has happened in it."""
    lock = threading.Lock()
    number, events, running, run, stopped = 0, [], False, None, False
    begin, worker, agents, answer = 0, False, None, ""


def emit(**event):
    with Job.lock:
        event["t"] = round(time.time() - Job.begin, 1)
        if Job.worker:  # on the hosted site each run is its own process and prints its events
            sys.__stdout__.write(json.dumps(event) + "\n")
            sys.__stdout__.flush()
        else:
            Job.events.append(event)


def say(*args, **kwargs):
    """Print in Terminal, but stay quiet on the hosted site."""
    if not Job.worker:
        builtins.print(*args, **kwargs)


def show(*args, **kwargs):
    """Replaces print inside the swarm: still prints, and tells the page."""
    say(*args, **kwargs)
    line = " ".join(str(a) for a in args).strip()
    busy = re.match(r"\.\.\. (.+) is busy, retrying in (\d+)s", line)
    if busy:
        emit(type="status", who=busy[1], state="busy", stage=busy[2])
    elif line[:2] in ("! ", "= "):
        emit(type="note", text=line[2:300])


swarm.print = calculator.print = show


class LiveRun(swarm.Run):
    care = {"brief": True, "think": "low", "reviews": 0}

    def __init__(self, max_calls):
        super().__init__(max_calls)
        self.late, self.workers, self.over, self.pending, self.draft = [], [], False, set(), ""

    def join(self, agent):
        """A slow agent has arrived: it can check the draft and take over failed work."""
        if self.over:
            return
        agent.late = True
        self.late.append(agent)
        self.workers.append(agent)
        self.log(agent.name, "late", "has arrived and will check the work")

    def log(self, who, stage, text):
        if stage == "draft":
            self.draft = text
        super().log(who, stage, text)
        emit(type="log", who=who, stage=stage, text=text)


def watch(agent, slow=False):
    """Report when an agent starts and stops thinking."""
    ask = agent.ask

    def live_ask(system, user):
        stage = re.match(r"STAGE: ([A-Z ]+)", system)
        emit(type="status", who=agent.name, state="working", stage=stage[1].lower() if stage else "")
        try:
            if slow:
                time.sleep(random.uniform(0.7, 2))
            return ask(system, user)
        finally:
            if not getattr(agent, "out", False):
                emit(type="status", who=agent.name, state="idle", stage="")
    agent.ask = live_ask
    return agent


# ---------- agents that adapt to the task ----------

BRIEF = {
    "PLAN": "Use 2 or 3 subtasks. depends_on must be empty for all of them.",
    "WORK": "Be brief: under 250 words unless the task needs more.",
    "CRITIC": "Give only the 3 most serious problems, in under 150 words.",
    "FINAL": "Be concise, but cover everything the TASK asks for.",
}
# how much care each kind of run gets
SIMPLE = {"brief": True, "think": "low", "reviews": 0}
MEDIUM = {"brief": False, "think": "low", "reviews": 1}
HARD = {"brief": False, "think": None, "reviews": 2}


class LiveAgent(swarm.Agent):
    """Same agent, but it gives up on a busy API sooner and can think less or more."""
    out = checked = False

    def ask(self, system, user):
        care = self.run.care
        stage = re.match(r"STAGE: ([A-Z]+)", system)
        if care["brief"] and stage:
            system += " " + BRIEF.get(stage[1], "")
        quick = stage and stage[1] in ("PITCH", "VOTE", "QUICK", "FOLLOWUPS")
        patient = stage and stage[1] in ("PITCH", "RECHECK")  # nobody waits for a late pitch, so keep trying
        tries = 6 if patient else 1 if stage and stage[1] in ("QUICK", "FOLLOWUPS") else 3
        data = {"model": self.model, self.token_param: 3000 if care["think"] or quick else 4000,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        if care["think"] or quick:
            data["reasoning_effort"] = "low"
        if stage and stage[1] == "CRITIC":
            self.checked = True
        error = "unknown error"
        for attempt in range(tries):
            if self.out:
                break
            self.run.count_call()
            wait = min(3 * 2 ** attempt, 30) if patient else 2 if care["brief"] else 4 * (attempt + 1)
            try:
                with urllib.request.urlopen(post(self.url, self.key, data),
                                            timeout=40 if care["think"] else 80) as reply:
                    choice = json.load(reply)["choices"][0]
                cut = choice.get("finish_reason") == "length"
                if choice["message"].get("content"):
                    if cut:
                        show(f"  ! {self.name}'s reply was cut short")
                    return choice["message"]["content"]
                error = "empty reply"
                if cut:
                    break
            except urllib.error.HTTPError as e:
                error = f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}"
                if e.code in (400, 422) and data.pop("reasoning_effort", None):
                    continue  # this model has no thinking setting: ask again without it
                if e.code == 413 and data[self.token_param] > 1500:
                    data[self.token_param] //= 2
                elif e.code == 429:
                    try:
                        wait = float(e.headers.get("Retry-After") or 5)
                    except ValueError:
                        wait = 5
                    if wait > (60 if patient else 15 if care["brief"] else 35):
                        break  # another agent will be quicker
                elif e.code < 500 or attempt and care["brief"] and not patient:
                    break
            except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
                error = repr(e)
                if not patient and (attempt or "timed out" in error):
                    break
            if attempt < tries - 1 and not self.out:
                show(f"  ... {self.name} is busy, retrying in {round(wait)}s")
                time.sleep(wait)
                if not self.out:
                    emit(type="status", who=self.name, state="working",
                         stage=stage[1].lower() if stage else "")
        raise swarm.AgentFailed(f"{self.name}: {error}")


class FakeAgent(swarm.DemoAgent):
    """Free pretend agent that also knows the new way of voting."""
    out = False

    def ask(self, system, user):
        reply = super().ask(system, user)
        if "STAGE: PITCH" in system:
            return "DIFFICULTY: 3\n" + reply
        if "STAGE: FOLLOWUPS" in system:
            return json.dumps({"questions": ["Can you explain the first part in more detail?",
                                             "What is most likely to go wrong?",
                                             "What should I do first?"]})
        if "STAGE: VOTE" in system:
            labels = re.findall(r"^Candidate (\w+):", user, re.M)
            return json.dumps({"scores": {c: {k: random.randint(1, 5) for k in CRITERIA}
                                          for c in labels}, "reason": "clearest plan"})
        return reply


def post(url, key, data):
    return urllib.request.Request(url, json.dumps(data).encode() if data else None, {
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "User-Agent": "mini-swarm/1.0"})


def middle(numbers):
    return sorted(numbers)[len(numbers) // 2]


def with_history(question, thread):
    """Give the models the conversation so far, cut short to fit small free plans."""
    if not thread:
        return question
    past = "\n\n".join(f"QUESTION: {x['q'][:400]}\nANSWER: {x['a'][:2600 if x is thread[-1] else 500]}"
                       for x in thread[-3:])
    return (f"{question}\n\n(This is a follow-up question. Answer only this question, using the "
            f"conversation so far as background.)\n\nCONVERSATION SO FAR:\n{past}")


def clean_thread(thread):
    return [{"q": str(x["q"])[:2000], "a": str(x["a"])[:6000]} for x in (thread or [])[-3:]]


def follow_ups(agent, task, final):
    """Three questions the person may want to ask next. Never worth failing a run for."""
    def check(d):
        return [" ".join(str(q).split())[:140] for q in d["questions"] if str(q).strip()][:3]
    try:
        questions = check(swarm.parse_json(agent.ask(
            "STAGE: FOLLOWUPS. Write 3 short follow-up questions this person may want to ask next. "
            "Make each one specific to the answer and under 12 words: one that goes deeper, one "
            "that tests a weak point, one on what to do next. Write them as the person would say "
            'them. Reply only with JSON: {"questions": ["...", "...", "..."]}',
            f"TASK: {task[:1500]}\n\nANSWER:\n{final[:3500]}")))
        emit(type="followups", questions=questions)
    except (swarm.AgentFailed, swarm.BudgetExceeded, ValueError, KeyError, TypeError):
        pass


def quick_answer(agents, question, thread, run):
    """Greetings and one-line questions don't need a team. Three agents look at the task and
    the first to reply decides: it answers directly, or says TEAM."""
    if len(question) > 200:
        return None
    replies, change, begin = [], threading.Condition(), time.time()
    asked = random.sample(agents, min(3, len(agents)))

    def look(agent):
        try:
            text = agent.ask(
                "STAGE: QUICK. If this message is a greeting, small talk, or a simple question "
                "that needs only a sentence or two and no calculation, comparison, plan, research "
                "or judgement, reply to it directly in under 60 words. "
                + ("Also reply directly, in under 150 words, if it only asks to explain, shorten or "
                   "reword something in the conversation so far. " if thread else "")
                + "For anything else, or if you are unsure, reply with only the word TEAM.",
                with_history(question, thread)).strip()
        except (swarm.AgentFailed, swarm.BudgetExceeded):
            text = ""
        with change:
            replies.append((agent, text))
            change.notify()

    for a in asked:
        threading.Thread(target=look, args=(a,), daemon=True).start()
    with change:
        while not any(t for _, t in replies) and len(replies) < len(asked):
            if Job.stopped or time.time() - begin > 12:
                break
            change.wait(1)
        first = next(((a, t) for a, t in replies if t), None)
    if Job.stopped:
        raise swarm.BudgetExceeded()
    if not first or re.search(r"\bTEAM\b", first[1]) or len(first[1]) > (1600 if thread else 700):
        return None
    run.log(first[0].name, "quick", "answered this directly, because it didn't need a team")
    return first[1]


def gather(agents, task, mode, run):
    """Everyone pitches at once and rates the difficulty. Harder tasks wait longer for slow
    agents. Any that are still not done keep trying, and join as checkers when they arrive."""
    ready, finished, change, begin = [], [], threading.Condition(), time.time()
    started = False

    def pitch(agent):
        text = None
        try:
            text = agent.ask(
                "STAGE: PITCH. Several AI agents must choose one leader to plan and review the "
                "task. Your first line must be DIFFICULTY: and a number from 1 to 5, where 1 is a "
                "quick question, 3 has several linked parts, and 5 needs calculations, many "
                "constraints or careful checking. Then, in under 80 words, say how you would split "
                "up the task and what is most likely to go wrong. Do not answer the task. Do not "
                "name your model or company.", f"TASK: {task}")
        except swarm.AgentFailed as e:
            if not agent.out:
                show(f"  ! {e}")
        except swarm.BudgetExceeded:
            pass
        with change:
            finished.append(agent)
            run.pending.discard(agent)
            if not text and not agent.out:
                emit(type="out", who=agent.name, what="not available",
                     text="could not be reached, so it is not part of this run")
            if text and started:
                run.join(agent)
            elif text and not agent.out:
                rated = re.search(r"DIFFICULTY\W*([1-5])", text, re.I)
                plan = re.sub(r"^.*DIFFICULTY\W*[1-5].*\n?", "", text, count=1, flags=re.I).strip()
                ready.append((agent, plan or text, int(rated[1]) if rated else 3))
            change.notify()

    for a in agents:
        threading.Thread(target=pitch, args=(a,), daemon=True).start()
    with change:
        while len(finished) < len(agents) and not Job.stopped:
            need, patience = len(agents), 75
            if mode == "fast":
                need, patience = 3, 20
            else:
                easy = len(ready) >= 3 and middle([d for *_, d in ready]) <= 2
                patience = (12 if easy else 40) if mode == "auto" else (25 if easy else 75)
            if len(ready) >= need or len(ready) >= 2 and time.time() - begin > patience:
                break
            change.wait(1)
        pitches, started = list(ready), True
        run.pending = {a for a in agents if a not in finished}
        for a in agents:
            if a not in finished:
                emit(type="out", who=a.name, what="running late",
                     text="is slow, so it can't be leader this time. It will check the work when it answers")
    if Job.stopped:
        raise swarm.BudgetExceeded()
    if len(pitches) < 2:
        raise SystemExit("Fewer than 2 agents answered. Wait a minute, then run it again.")
    level = middle([d for *_, d in pitches])
    run.care = (SIMPLE if mode == "fast" else (MEDIUM if level <= 2 else HARD) if mode == "careful" else
                SIMPLE if level <= 2 else MEDIUM if level == 3 else HARD)
    swarm.MAX_REVIEWS = rounds = run.care["reviews"]
    random.shuffle(pitches)  # fair order for voting and ties
    for a, text, d in pitches:
        run.log(a.name, "pitch", f"{text}\n\nDifficulty: {d} of 5")
    run.log("Everyone", "level", f"rated this {level} of 5 for difficulty, so "
            + ["the draft goes straight to the checkers", "the leader can send work back once",
               "the leader can send work back twice"][rounds])
    return pitches


class Picker:
    """Chooses who checks the draft: late agents first, since they had no part in writing it."""
    shuffle = staticmethod(random.shuffle)

    @staticmethod
    def sample(workers, count):
        late = [w for w in workers if getattr(w, "late", False)]
        rest = [w for w in workers if w not in late]
        return (late + random.sample(rest, len(rest)))[:max(count, len(late))][:4]


swarm.random = Picker

CRITERIA = {"fit": "Fits the task", "plan": "Clear plan", "risks": "Spots risks"}


def elect(pitches, task, run):
    """Each agent scores the other pitches. Its scores are turned into 10 points to share out,
    so a harsh or generous judge counts the same as any other."""
    labels = {f"C{i + 1}": p for i, p in enumerate(pitches)}

    def vote(agent):
        options = {c: p for c, p in labels.items() if p[0] is not agent}

        def check(d):
            scores = {c: [float(d["scores"][c][k]) for k in CRITERIA] for c in options}
            if not all(1 <= n <= 5 for row in scores.values() for n in row):
                raise ValueError("every score must be from 1 to 5")
            return scores, str(d.get("reason") or "No reason given.")
        scores, reason = swarm.ask_json(
            agent, "STAGE: VOTE. Score each candidate from 1 to 5 on three things. fit: it covers "
            "everything this task asks for. plan: the split is clear and practical. risks: it "
            "knows what could go wrong and needs checking. Judge the plan only: sounding confident "
            "or already answering the task earns nothing. Use the full range. Reply only with "
            'JSON: {"scores": {"<label>": {"fit": 3, "plan": 3, "risks": 3}}, "reason": '
            '"<one short sentence on your top choice>"}',
            f"TASK: {task}\n\n" + "\n\n".join(f"Candidate {c}: {p[1]}" for c, p in options.items()),
            check)
        total = sum(map(sum, scores.values()))
        points = {c: 10 * sum(row) / total for c, row in scores.items()}
        best = max(points, key=points.get)
        for c, p in options.items():  # models see labels, people see names
            reason = re.sub(rf"\b(?:candidate )?{c}\b", p[0].name, reason, flags=re.I)
        rows = "\n".join(f"| {options[c][0].name} | " + " | ".join(f"{n:g}" for n in row)
                         + f" | {points[c]:.1f} |" for c, row in scores.items())
        run.log(agent.name, "vote", f"{options[best][0].name} - {reason}\n\n| Agent | "
                + " | ".join(CRITERIA.values()) + " | Points |\n|---|---|---|---|---|\n" + rows)
        return {options[c][0].name: n for c, n in points.items()}

    agents = [p[0] for p in pitches]
    ballots = [b for _, b in swarm.in_parallel(vote, agents)]
    totals = {a.name: round(sum(b.get(a.name, 0) for b in ballots), 1) for a in agents}
    ranked = sorted(agents, key=lambda a: -totals[a.name])
    run.log(ranked[0].name, "leader", "elected, points: " + json.dumps(totals))
    return ranked


# ---------- finding more models ----------

PROVIDERS = {
    "Google": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "Groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "Mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "OpenRouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "NVIDIA": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
    "ChatGPT": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "Claude": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    "DeepSeek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "Grok": ("https://api.x.ai/v1", "XAI_API_KEY"),
}
PAID = ("ChatGPT", "Claude", "DeepSeek", "Grok")  # add one low-cost model at a time
CHEAP = {"ChatGPT": ["gpt-6-luna", "gpt-5.6-luna"], "Claude": ["claude-haiku-5-5"],
         "DeepSeek": ["deepseek-flash"]}


def token_param(provider):
    return "max_completion_tokens" if provider == "ChatGPT" else "max_tokens"


FIRST = {"Grok": r"^grok-[\d.]+$", "Google": r"gemini-[\d.]+-flash(-lite)?$", "Mistral": r"mistral-(medium|small|large)-latest$",
         "NVIDIA": r"(gpt-oss|instruct|nemotron|deepseek|kimi|glm|minimax)"}
NOT_CHAT = re.compile(r"embed|whisper|tts|speech|audio|guard|safety|image|video|vision|ocr|rerank|"
                      r"moderation|parse|reward|translate|detect|live|allam|-vl|content", re.I)
finding = threading.Lock()


def wanted_model(data):
    name = str(data.get("model") or "").strip()
    if name and not re.fullmatch(r"[\w./:@-]{1,120}", name):
        raise ValueError("That model name has characters that model names don't use.")
    return name


def fetch(url, key, data=None, timeout=40):
    try:
        with urllib.request.urlopen(post(url, key, data), timeout=timeout) as reply:
            return json.load(reply), 200, ""
    except urllib.error.HTTPError as e:
        return None, e.code, " ".join(e.read().decode(errors="replace").split())[:160]
    except (OSError, ValueError) as e:
        return None, 0, repr(e)


def save(path, text):
    """Write a private file in one step, so a crash can't leave half of it."""
    new = Path(str(path) + ".new")
    new.touch(mode=0o600)
    new.write_text(text, encoding="utf-8")
    new.replace(path)


def save_key(name, key):
    path = Path(".env")
    lines = [x for x in read(path).splitlines() if x.split("=")[0].strip() != name]
    save(path, "\n".join(lines + [f"{name}={key}"]) + "\n")
    os.environ[name] = key


def find_models(provider, key, agents, wanted=""):
    """Test chat models from one provider and add the ones that follow instructions: up to 2, or
    1 if they cost money, or only the model the person named."""
    base, key_env = PROVIDERS[provider]
    begin = time.time()
    if not key:
        return {"error": f"Paste your {provider} key first."}
    if wanted.lower() == provider.lower():
        wanted = ""  # the company's name, not a model
    refused = {"error": f"{provider} did not accept this key. Copy it again and check that nothing is missing."}
    have = {a["model"].removeprefix("models/") for a in agents}
    if wanted in have:
        return {"error": f"{wanted} is already in your list."}
    if wanted or provider in CHEAP:
        ids = [wanted] if wanted else [m for m in CHEAP[provider] if m not in have]
        if not ids:
            return {"error": f"The low-cost {provider} model is already in your list. To add another, type its name."}
    else:
        listing, status, error = fetch(base + "/models", key)
        if status in (400, 401, 403):
            return refused
        if not listing:
            return {"error": f"Could not reach {provider}: {error.replace(key, '...')}"}
        ids = [m["id"].removeprefix("models/") for m in listing.get("data") or []]
        ids = [i for i in ids if i not in have and not NOT_CHAT.search(i)
               and (provider != "OpenRouter" or i.endswith(":free"))]
        if provider in FIRST:
            ids = [i for i in ids if re.search(FIRST[provider], i)]
        if provider in ("Google", "Grok"):
            ids.sort(reverse=True)  # newest first
    added, notes, makers = [], [], set()
    for model in ids:
        maker = model.split("/")[0] if "/" in model and provider != "Groq" else model
        if len(added) == (1 if provider in PAID else 2) or len(notes) == 8 or time.time() - begin > 60:
            break
        if maker in makers:
            continue
        say(f"Testing {model} ...")
        reply, status, error = fetch(base + "/chat/completions", key, {
            "model": model, token_param(provider): 3000, "messages": [{"role": "user", "content":
            'A pen costs 12 rupees and a book costs 40. What do 3 pens and 1 book cost? '
            'Reply only with JSON: {"total": <number>}'}]}, timeout=25)
        if status == 401 or status == 400 and re.search(r"api key", error, re.I):
            return refused
        if status in (400, 402, 403, 429) and re.search(r"insufficient|credit|billing|balance", error, re.I):
            return {"error": f"Your {provider} account has no API credit. Add some in your {provider} "
                    "developer account" + (". A ChatGPT Plus subscription doesn't include it."
                                            if provider == "ChatGPT" else ".")}
        try:
            good = reply and float(swarm.parse_json(
                reply["choices"][0]["message"]["content"])["total"]) == 76
        except (ValueError, KeyError, IndexError, TypeError):
            good = False
        if not good:
            why = ("busy or over its limit" if status in (429, 413) or status >= 500 else
                   "wrong answer to a simple test" if reply else "no model with that name for this key" if wanted else
                   "not available with this key")
            notes.append(f"{model}: {why}")
            continue
        makers.add(maker)
        name = model.split("/")[-1].replace(":free", "")
        while name in [a["name"] for a in agents]:
            name += f" ({provider})"
        agents.append({"name": name, "base_url": base, "key_env": key_env, "model": model,
                       "token_param": token_param(provider), "extra": True})
        added.append(name)
    return {"added": added, "notes": notes, "entries": agents[len(agents) - len(added):]}


def config():
    if Job.agents is not None:
        return Job.agents
    return json.loads(Path("agents.json").read_text(encoding="utf-8"))


def second_check(final, leader, task, mode, run):
    """Slow agents never lead, but they always get a say: any that missed the draft go through
    the finished answer in detail. The leader fixes what they find."""
    begin, patience = time.time(), {"fast": 45, "auto": 90}.get(mode, 150)
    while run.pending and time.time() - begin < patience and not Job.stopped:
        time.sleep(0.3)
    slow = [a for a in run.late if not a.checked]
    notes = swarm.in_parallel(lambda a: a.ask(
        "STAGE: RECHECK. You did not write this answer. Go through it in detail. Redo every "
        "calculation, compare each part with the TASK, and look for contradictions, missing parts "
        "and facts stated without evidence. If nothing serious is wrong, reply only OK. Otherwise "
        "list each serious problem and its fix. No praise.",
        f"TASK: {task}\n\nANSWER:\n{final}"), slow) if slow and not Job.stopped else []
    for a, note in notes:
        run.log(a.name, "recheck", note)
    problems = "\n\n".join(n for _, n in notes if len(n) > 40 or not re.match(r"\W*OK\b", n, re.I))
    if not problems or Job.stopped:
        return final
    others = [a for a in run.workers if a is not leader]
    try:
        fixed = swarm.ask_first(
            [leader] + others, "STAGE: FINAL REVISION. You are the leader. Fix every valid "
            "criticism and return the complete corrected answer, written for a person to read. Keep "
            "everything that was right. Do not mention the criticism or this check. Keep the short "
            "list titled 'Unverified assumptions' at the end.",
            f"TASK: {task}\n\nDRAFT:\n{final}\n\nCRITICISM:\n{problems}")
        run.log(leader.name, "revised", "corrected the answer")
        return fixed
    except (swarm.AgentFailed, swarm.BudgetExceeded):
        return f"{final}\n\n### Problems found in the second check, not fixed yet\n\n{problems}"


def usable():
    """Agents that have a key and are switched on."""
    swarm.load_env()
    return [c for c in config() if os.environ.get(c["key_env"]) and not c.get("off")]


def team():
    swarm.load_env()
    where = {env: name for name, (_, env) in PROVIDERS.items()}
    return {"agents": [{"name": c["name"], "model": c["model"], "on": not c.get("off"),
                        "from": where.get(c["key_env"], "")}
                       for c in config() if os.environ.get(c["key_env"])],
            "providers": [{"name": name, "key": bool(os.environ.get(env))}
                          for name, (_, env) in PROVIDERS.items()]}


def work(question, demo, mode, run, thread):
    begin, agents, final = time.time(), [], None
    task = with_history(question, thread)
    try:
        if demo:
            agents = [FakeAgent(n, run) for n in ("Asha", "Bolt", "Cleo", "Dev")]
        else:
            agents = [LiveAgent(c, run) for c in usable()]
        if len(agents) < 2:
            raise SystemExit("Switch on at least 2 agents under Models.")
        emit(type="agents", names=[a.name for a in agents])
        agents = [watch(a, demo) for a in agents]
        final = None if demo else quick_answer(agents, question, thread, run)
        if final is None:
            ranked = elect(gather(agents, task, mode, run), task, run)
            for leader in ranked:
                try:
                    run.workers = [a for a in ranked if a is not leader] + run.late
                    final = swarm.lead(leader, run.workers, task, run)
                    slow = [a.name for a in agents
                            if a in run.pending or a in run.late and not getattr(a, "checked", 1)]
                    if slow:
                        run.draft = ""
                        Job.answer = final
                        emit(type="answer", final=final, waiting=slow)
                        final = second_check(final, leader, task, mode, run)
                    Job.answer = final
                    emit(type="answer", final=final, waiting=[])
                    follow_ups(leader, task, final)
                    break
                except swarm.AgentFailed as e:
                    show(f"  ! leader {leader.name} failed ({e}); next in line takes over")
            else:
                raise SystemExit("Every agent was busy or failed. Wait a minute, then run it again.")
        (run.dir / "final.md").write_text(final, encoding="utf-8")
        say(f"Finished in {run.calls} calls. Saved in {run.dir}")
        emit(type="done", final=final, id=run.dir.name, calls=run.calls,
             seconds=round(time.time() - begin))
    except swarm.BudgetExceeded:
        if Job.answer:
            (run.dir / "final.md").write_text(Job.answer, encoding="utf-8")
            emit(type="done", final=Job.answer, calls=run.calls, seconds=round(time.time() - begin))
            return
        emit(type="error", text="You stopped this run. The work so far is saved in its transcript."
             if Job.stopped else f"Stopped at the limit of {swarm.MAX_CALLS} calls. "
             "The work so far is saved in its transcript.")
    except (SystemExit, Exception) as e:
        emit(type="error", text=str(e) or repr(e))
    finally:
        run.over = True
        for a in agents:
            a.out = True  # stop any that are still trying
        if not Job.worker:
            with Job.lock:
                (run.dir / "events.json").write_text(json.dumps(Job.events), encoding="utf-8")
        with Job.lock:
            Job.running = False


def start(task, demo, mode, thread):
    with Job.lock:
        if Job.running or finding.locked():
            return False
        run = LiveRun(swarm.MAX_CALLS)
        Job.number += 1
        Job.events = [{"type": "start", "task": task, "demo": demo, "thread": thread, "t": 0}]
        Job.begin, Job.answer = time.time(), ""
        Job.running, Job.run, Job.stopped = True, run, False
    (run.dir / "task.json").write_text(json.dumps({"task": task, "demo": demo, "mode": mode}), encoding="utf-8")
    builtins.print(f"\nRunning: {task[:100]}")
    threading.Thread(target=work, args=(task, demo, mode, run, thread), daemon=True).start()
    return True


def read(path):
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def about(folder):
    try:
        return json.loads(read(folder / "task.json") or "{}")
    except ValueError:
        return {}


def past_runs():
    out = []
    for folder in sorted(Path("runs").glob("*"), reverse=True):
        final = read(folder / "final.md")
        if not RUN_ID.fullmatch(folder.name) or not final:
            continue
        info = about(folder)
        first = next((x for x in final.splitlines() if re.search(r"\w{3}", x)), "")
        title = info.get("task") or re.sub(r"[*#>`_|{}\[\]\"]", "", first).strip()
        demo = info.get("demo", final.startswith("Demo final answer"))
        out.append({"id": folder.name, "title": title[:160], "demo": demo})
    return out[:60]


def past_run(run_id):
    folder = Path("runs") / run_id
    text = read(folder / "transcript.md")
    marks = list(HEADING.finditer(text))
    events = [{"type": "log", "stage": m[1], "who": m[2].strip(),
               "text": text[m.end():n.start() if n else len(text)].strip()}
              for m, n in zip(marks, marks[1:] + [None])]
    names = list(dict.fromkeys(e["who"] for e in events if e["stage"] == "pitch"))
    try:  # newer runs also keep the timing of every step
        events = json.loads(read(folder / "events.json"))
        names = next(e["names"] for e in events if e["type"] == "agents")
    except (ValueError, StopIteration):
        pass
    return {"id": run_id, "task": about(folder).get("task", ""), "names": names,
            "events": events, "final": read(folder / "final.md")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, status=200, kind="application/json"):
        body = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Only this computer's own page may talk to the swarm."""
        if self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost"):
            return True
        self.send({"error": "Not allowed"}, 403)
        return False

    def do_GET(self):
        if not self.local():
            return
        url = urlparse(self.path)
        if url.path == "/":
            return self.send(page(False), kind="text/html")
        if url.path == "/team":
            try:
                return self.send(team())
            except (OSError, ValueError, KeyError) as e:
                return self.send({"agents": [], "providers": [], "error": f"Can't read agents.json: {e}"})
        if url.path == "/state":
            query = parse_qs(url.query)
            job, since = (int(query.get(k, ["0"])[0] or 0) for k in ("job", "since"))
            with Job.lock:
                since = since if job == Job.number else 0
                return self.send({"job": Job.number, "from": since, "events": Job.events[since:],
                                  "running": Job.running, "t": round(time.time() - Job.begin, 1), "calls": Job.run.calls if Job.run else 0,
                                  "max": swarm.MAX_CALLS})
        if url.path == "/runs":
            return self.send(past_runs())
        run_id = url.path.removeprefix("/runs/")
        if RUN_ID.fullmatch(run_id) and (Path("runs") / run_id).is_dir():
            return self.send(past_run(run_id))
        self.send({"error": "Not found"}, 404)

    def do_POST(self):
        if not self.local():
            return
        if self.headers.get("Content-Type") != "application/json":
            return self.send({"error": "Not allowed"}, 403)
        try:
            data = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 100_000)))
            task = str(data.get("task", "")).strip()
        except (ValueError, TypeError, AttributeError):
            return self.send({"error": "Bad request"}, 400)
        if self.path == "/run":
            if not task:
                return self.send({"error": "Write a task first."}, 400)
            mode = data.get("mode") if data.get("mode") in ("fast", "careful") else "auto"
            if not start(task, bool(data.get("demo")), mode, clean_thread(data.get("thread"))):
                return self.send({"error": "The agents are busy. Wait for them to finish, or stop the run."}, 409)
            return self.send({"ok": True})
        if self.path == "/models":
            if Job.running or not finding.acquire(blocking=False):
                return self.send({"error": "Wait for the agents to finish first."}, 409)
            try:
                if "off" in data:
                    agents = config()
                    for a in agents:
                        if a["name"] == data.get("name"):
                            a["off"] = bool(data["off"])
                    save("agents.json", json.dumps(agents, indent=2))
                    return self.send({"ok": True})
                key = str(data.get("key") or "").strip()
                if data.get("provider") not in PROVIDERS:
                    return self.send({"error": "Choose a provider."}, 400)
                if key and not re.fullmatch(r"[\w.:-]{10,300}", key):
                    return self.send({"error": "That doesn't look like a key. Copy it again without spaces."}, 400)
                swarm.load_env()
                key_env, agents = PROVIDERS[data["provider"]][1], config()
                result = find_models(data["provider"], key or os.environ.get(key_env, ""), agents,
                                     wanted_model(data))
                if key and "error" not in result:
                    save_key(key_env, key)
                if result.get("added"):
                    save("agents.json", json.dumps(agents, indent=2))
                return self.send(result, 400 if "error" in result else 200)
            except ValueError as e:
                return self.send({"error": str(e)}, 400)
            except (OSError, KeyError) as e:
                return self.send({"error": f"Can't update agents.json: {e!r}"}, 400)
            finally:
                finding.release()
        if self.path == "/stop":
            if Job.run and Job.running:
                Job.stopped, Job.run.max_calls = True, 0
            return self.send({"ok": True})
        self.send({"error": "Not found"}, 404)


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Swarm by Avani Singh</title>
<style>
:root{--ink:#e9eeff;--soft:#97a5cd;--bg:#04060f;--paper:#0a1024;--rule:#1e2a50;--pitch:#5f8dff;--vote:#cddcff;--lead:#ffc878;--work:#58cbe4;--check:#b39bff}
*{box-sizing:border-box}
html{color-scheme:dark}
body{margin:0;background:radial-gradient(90% 760px at 50% 420px,#0c1a52 0,#070d2a 45%,var(--bg) 100%) no-repeat var(--bg);color:var(--ink);font:16px/1.5 "Avenir Next",Avenir,"Segoe UI",Ubuntu,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:22px 26px 90px}
header{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;margin-bottom:18px}
h1{font-size:22px;font-weight:600;margin:0;line-height:1}
header p{margin:0;color:var(--soft)}
button,select,input,textarea{font:inherit;color:var(--ink)}
button{font-weight:600;border:0;background:none;padding:9px 16px;border-radius:9px;cursor:pointer}
button.main{background:var(--ink);color:#071034;padding:9px 26px}
button.line{box-shadow:inset 0 0 0 1px #4b5f9e}
button.text{padding:9px 6px;font-weight:500;text-decoration:underline;text-underline-offset:4px;text-decoration-thickness:1px;text-decoration-color:#5a6da8}
button:hover:not(:disabled){background:#fff;color:#071034}button.text:hover:not(:disabled){background:none;color:#fff;text-decoration-color:currentColor}
button:disabled{opacity:.4;cursor:default}
:focus-visible{outline:2px solid var(--lead);outline-offset:3px}
[hidden]{display:none!important}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
#form,#models{background:rgba(9,15,38,.78);box-shadow:inset 0 0 0 1px #24325f;border-radius:16px}
#task{display:block;width:100%;min-height:74px;border:0;background:none;resize:vertical;padding:17px 20px 6px;font-size:19px;line-height:1.45;border-radius:16px}
#task::placeholder,input::placeholder{color:#8190bb;opacity:1}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:6px 12px 12px 20px}.bar .gap{flex:1}
select,#add>input,#follow input{background:#0d1533;border:1px solid #33437a;border-radius:9px;padding:8px 11px;min-width:0}
input[type=checkbox]{width:18px;height:18px;margin:0;accent-color:var(--pitch)}
#models{margin-top:12px;padding:18px 20px;position:relative;z-index:2;background:#0a1024}#models h2{margin:0 0 6px}
#agents{list-style:none;margin:0 0 18px;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:0 26px}
#agents label{display:flex;gap:10px;align-items:center;padding:8px 0;border-bottom:1px solid var(--rule);cursor:pointer}#agents small{margin-left:auto;color:var(--soft)}
#add{display:flex;gap:10px;flex-wrap:wrap}#add>input{flex:2;min-width:200px}#add>#wanted{flex:1}
#provider{flex-basis:100%;display:grid;gap:8px;margin-bottom:4px}#provider div{display:flex;flex-wrap:wrap;gap:8px;align-items:center}#provider b{font-weight:400;color:var(--soft);width:108px}
#provider label{position:relative;cursor:pointer}#provider input{position:absolute;opacity:0;inset:0}#provider span{display:block;padding:6px 14px;border-radius:9px;border:1px solid #33437a;font-weight:500}#provider input:checked+span{background:var(--ink);border-color:var(--ink);color:#071034}#provider input:focus-visible+span{outline:2px solid var(--lead);outline-offset:3px}#provider .has::after{content:" (key saved)";font-weight:400}
#models p{margin:10px 0 0;color:var(--soft);max-width:80ch}a{color:inherit}
.msg{margin:12px 0 0;padding:12px 20px;background:#2b2413;color:#ffe2b4;box-shadow:inset 0 0 0 1px #6b5524;border-radius:14px;position:relative;z-index:2}
h2{font-size:20px;line-height:1.2;margin:0;font-weight:600}
#stage{position:relative;height:540px;margin:0 calc(50% - 50vw);overflow:hidden;transition:height .9s cubic-bezier(.3,0,.1,1)}
#stage.small{height:400px}
#stage canvas{position:absolute;inset:0;width:100%;height:100%}
#cap{position:absolute;left:0;right:0;bottom:26px;margin:0 auto;padding:0 24px;max-width:26em;text-align:center;font-size:29px;line-height:1.25;font-weight:400;letter-spacing:-.2px;text-wrap:balance}
#cap span{display:inline-block;white-space:pre}
#scene{position:absolute;right:max(26px,calc(50vw - 564px));top:16px;color:var(--soft)}
@media(prefers-reduced-motion:no-preference){#cap span{opacity:0;filter:blur(9px);animation:word .7s ease-out forwards}@keyframes word{to{opacity:1;filter:none}}.b.open{animation:p 1.4s ease-in-out infinite alternate}@keyframes p{to{filter:brightness(1.2)}}}
@media(prefers-reduced-motion:reduce){#stage{transition:none}}
.lane{display:grid;grid-template-columns:190px minmax(0,1fr);align-items:center;border-top:1px solid var(--rule);min-height:44px}.lane:last-child{border-bottom:1px solid var(--rule)}
.who{text-align:left;padding:5px 10px 5px 0;font-weight:500;line-height:1.2;border-radius:0;overflow-wrap:anywhere}.who:hover:not(:disabled){background:none;color:#fff;text-decoration:underline;text-underline-offset:4px}
.who small{display:block;font-weight:400;color:var(--soft);font-size:13.5px;margin-top:2px}
.lane.leader .who{color:var(--lead)}.lane.dim{opacity:.5}.lane.picked .who{text-decoration:underline;text-underline-offset:4px}
.track{position:relative;height:24px}
.b{position:absolute;top:0;height:24px;min-width:5px;padding:0 7px;border-radius:4px;font-size:12.5px;line-height:24px;font-weight:600;text-align:left;white-space:nowrap;overflow:hidden;color:#071034;border-right:2px solid var(--bg)}
.b.tiny{padding:0;color:transparent}.b:hover:not(:disabled){background:#fff;color:#071034}.b.tiny:hover{color:transparent}
.pitch,.quick,.followups{background:var(--pitch)}.vote{background:var(--vote)}.plan,.review,.final{background:var(--lead)}.work{background:var(--work)}.critic,.recheck{background:var(--check)}
.busy{background:repeating-linear-gradient(135deg,#1c2950 0 5px,#2a3a6b 5px 10px);color:var(--ink)}
.legend{display:flex;gap:6px 18px;flex-wrap:wrap;margin:12px 0 0;color:var(--soft);font-size:14px}.legend i{display:inline-block;width:14px;height:14px;border-radius:4px;vertical-align:-2px;margin-right:6px}
#time{margin-top:30px}#time .head{margin-bottom:4px}
.cols{display:grid;grid-template-columns:minmax(0,1.75fr) minmax(0,1fr);gap:30px;margin-top:22px;align-items:start}.cols:has(#answer[hidden]) #log{grid-column:1/-1}
.answer{background:var(--paper);box-shadow:inset 0 0 0 1px #24325f;border-radius:16px;padding:24px 28px 30px}
.head{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px;min-height:42px}
#checking{margin:0 0 14px;padding:10px 14px;background:#1c1840;color:#ddd4ff;border-radius:9px}
#next{margin-top:26px;border-top:1px solid var(--rule);padding-top:18px}#next h3{margin:0 0 10px;font-size:17px;font-weight:600}
#ideas{display:grid;gap:8px;justify-items:start}#ideas button{text-align:left;background:#141e45;font-weight:500;line-height:1.35}#ideas button:hover:not(:disabled){background:#fff}
#follow{display:flex;gap:8px;margin-top:10px}#follow input{flex:1}
#thread{margin-top:22px;border-top:1px solid var(--rule)}#thread details{border-bottom:1px solid var(--rule);padding:10px 2px}#thread summary{cursor:pointer;font-weight:600;overflow-wrap:anywhere}#thread .md{padding:10px 0 4px 16px}
#feed{max-height:640px;overflow:auto;border-top:1px solid var(--rule)}#feed>*{margin:0;border-bottom:1px solid var(--rule);padding:9px 2px}#feed summary{cursor:pointer}#feed .md{padding:6px 0 4px 16px;font-size:15px}#feed .won{color:var(--lead)}
.md{overflow-wrap:anywhere}.md>:first-child{margin-top:0}.md p,.md ul,.md ol,.md blockquote{margin:0 0 12px;max-width:72ch}.md ul,.md ol{padding-left:22px}
.md h3{font-size:21px;line-height:1.25;margin:24px 0 8px}.md h4{font-size:17px;margin:18px 0 6px}
.md pre{background:#050918;border-radius:9px;padding:12px 14px;overflow:auto;font-size:14px}.md code{background:#050918;padding:1px 4px;border-radius:4px;font-size:.9em}.md pre code{padding:0}
.md blockquote{padding-left:14px;border-left:3px solid var(--check)}.md hr{border:0;border-top:1px solid var(--rule);margin:20px 0}
.scroll{overflow-x:auto;margin:0 0 16px}table{border-collapse:collapse;font-size:15px;min-width:100%}th,td{text-align:left;vertical-align:top;padding:8px 14px 8px 0;border-bottom:1px solid var(--rule);overflow-wrap:normal}th{border-bottom:1px solid #6275b3}
.past{margin-top:44px}.past ul{list-style:none;padding:0;margin:10px 0 0;border-top:1px solid var(--rule)}.past li{display:flex;gap:8px;align-items:center;border-bottom:1px solid var(--rule);padding:5px 0}
.past li div{flex:1;min-width:0}.past li div>*{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.past strong{font-weight:500}.past small{color:var(--soft);font-size:14px}
@media(max-width:860px){.cols{grid-template-columns:minmax(0,1fr)}}
@media(max-width:560px){.wrap{padding:16px 14px 60px}.lane{grid-template-columns:118px minmax(0,1fr)}.who{font-size:14.5px}#cap{font-size:21px;bottom:16px}.answer{padding:18px 16px}.bar{padding-left:12px}.past li{flex-wrap:wrap}.past li div{flex-basis:100%}#provider b{width:100%}#stage{height:500px}}
</style>
__COUNTER__</head>
<body>
<div class="wrap">
<header><h1>Swarm</h1><p>AI models that elect a leader and work as a team. Built by Avani Singh.</p></header>
<form id="form">
<textarea id="task" maxlength="8000" aria-label="Task" placeholder="What should the team work on?"></textarea>
<div class="bar">
<select id="mode" aria-label="Mode"><option value="auto">Auto: match the task</option><option value="fast">Fast: start with the first 3</option><option value="careful">Careful: check twice</option></select>
<button type="button" class="text" id="toggle" aria-expanded="false" aria-controls="models">Models</button><span class="gap"></span>
<button type="button" class="text" id="demo">Try a free demo</button>
<button type="button" class="line" id="stop" hidden>Stop</button>
<button class="main" id="go">Run</button></div>
</form>
<section id="models" hidden><h2>Models</h2><ul id="agents"></ul>
<form id="add"><div id="provider" role="radiogroup" aria-label="Provider"></div><input type="password" id="key" autocomplete="off" aria-label="API key"><input type="text" id="wanted" maxlength="120" autocomplete="off" spellcheck="false" aria-label="Model name, optional" placeholder="Exact model name (optional)"><button class="line" id="find">Find models</button></form>
<p id="hint"></p><p id="found" role="status"></p></section>
<p class="msg" id="msg" role="alert" hidden></p>
<p id="now" class="sr" aria-live="polite"></p>
<section id="stage"><canvas id="light" role="img" aria-label="Each model shown as a light. During the vote, beams carry points between them."></canvas><p id="cap" aria-hidden="true"></p><button type="button" class="text" id="scene" hidden></button></section>
<section id="thread" aria-label="Earlier in this conversation" hidden></section>
<div class="cols">
<section class="answer" id="answer" hidden><div class="head"><h2>Answer</h2><button class="line" id="copy">Copy</button></div><p id="checking" hidden></p><div class="md" id="final"></div>
<div id="next"><h3 id="nexttitle">Ask a follow-up</h3><div id="ideas"></div><form id="follow"><input id="ask" type="text" maxlength="2000" aria-labelledby="nexttitle" placeholder="Type your own question"><button class="line" id="askgo">Ask</button></form></div></section>
<section id="log" hidden><div class="head"><h2 id="feedtitle">What happened</h2><button class="text" id="all" hidden>Show everyone</button></div><div id="feed" tabindex="0" aria-label="Events"></div></section>
</div>
<section id="time" hidden><div class="head"><h2>Timeline</h2></div>
<section class="lanes" id="lanes" aria-label="What each model is doing"></section>
<p class="legend" id="legend"></p></section>
<section class="past"><h2>Past runs</h2><ul id="runs"></ul></section>
</div>
<script>
const HOSTED=__HOSTED__,$=id=>document.getElementById(id);
const LABEL={quick:"Reading",pitch:"Pitch",vote:"Vote",plan:"Plan",work:"Work",review:"Review",final:"Write",critic:"Check",recheck:"Second check",followups:"Ideas",busy:"Waiting"};
const DOING={quick:"reading the task",pitch:"pitching",vote:"voting",plan:"making the plan",work:"working",review:"reviewing the work",final:"writing the answer",critic:"checking the draft",recheck:"doing a second check",followups:"suggesting follow-up questions"};
let S,playing=0,seen={job:0,n:0},live=null,online=true,clock=0;
const esc=t=>String(t).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function inline(t){
  const codes=[];
  t=esc(t).replace(/`([^`]+)`/g,(_,c)=>"\u0001"+(codes.push(c)-1)+"\u0001");
  t=t.replace(/&lt;br\s*\/?&gt;/gi,"<br>").replace(/\*\*(.+?)\*\*/g,"<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\w)/g,"$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,'<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return t.replace(/\u0001(\d+)\u0001/g,(_,i)=>"<code>"+codes[i]+"</code>");
}
function md(text){
  const L=text.replace(/\r/g,"").split("\n"),out=[];let i=0;
  const bullet=/^(\s*)([-*+•]|\d+[.)])\s+(.*)/, cells=r=>r.trim().replace(/^\||\|$/g,"").split(/(?<!\\)\|/).map(c=>inline(c.trim()));
  while(i<L.length){
    const l=L[i];let m;
    if(!l.trim()){i++;continue}
    if(/^\s*```/.test(l)){const b=[];i++;while(i<L.length&&!/^\s*```/.test(L[i]))b.push(L[i++]);i++;out.push("<pre><code>"+esc(b.join("\n"))+"</code></pre>");continue}
    if(m=l.match(/^\s*(#{1,6})\s+(.*)/)){const h=m[1].length<3?3:4;out.push(`<h${h}>${inline(m[2])}</h${h}>`);i++;continue}
    if(/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)){out.push("<hr>");i++;continue}
    if(/^\s*\|/.test(l)&&/^\s*\|?[\s:|-]*-[\s:|-]*$/.test(L[i+1]||"")){
      const n=cells(l).length,fit=c=>c.length>n?[...c.slice(0,n-1),c.slice(n-1).filter(Boolean).join("<br>")]:c;let t="<tr>"+cells(l).map(c=>`<th scope="col">${c}</th>`).join("")+"</tr>";i+=2;
      while(i<L.length&&/^\s*\|/.test(L[i]))t+="<tr>"+fit(cells(L[i++])).map(c=>`<td>${c}</td>`).join("")+"</tr>";
      out.push(`<div class="scroll"><table>${t}</table></div>`);continue}
    if(/^\s*>/.test(l)){const b=[];while(i<L.length&&/^\s*>/.test(L[i]))b.push(L[i++].replace(/^\s*>\s?/,""));out.push("<blockquote>"+md(b.join("\n"))+"</blockquote>");continue}
    if(m=l.match(bullet)){
      const base=m[1].length,tag=/\d/.test(m[2])?"ol":"ul",from=parseInt(m[2])||1;let items=[];
      while(i<L.length){
        const k=L[i].match(bullet);
        if(k&&k[1].length<=base+1&&(/\d/.test(k[2])?"ol":"ul")==tag&&k[1].length>=base){items.push([k[3]]);i++}
        else if(L[i].trim()&&/^\s{2,}/.test(L[i])&&(k?k[1].length>base:true)){items.at(-1).push(L[i].replace(new RegExp("^\\s{1,"+(base+2)+"}"),""));i++}
        else if(!L[i].trim()&&(L[i+1]||"").match(bullet)&&/^\s/.test(L[i+1])|| !L[i].trim()&&((L[i+1]||"").match(bullet)||[])[1]?.length===base&&(/\d/.test(L[i+1].match(bullet)[2])?"ol":"ul")==tag)i++;
        else break}
      out.push(`<${tag}${tag=="ol"&&from>1?` start="${from}"`:""}>`+items.map(x=>"<li>"+inline(x[0])+(x.length>1?md(x.slice(1).join("\n")):"")+"</li>").join("")+`</${tag}>`);continue}
    const p=[l];i++;
    while(i<L.length&&L[i].trim()&&!/^\s*(#{1,6}\s|```|>|\|)/.test(L[i])&&!bullet.test(L[i])&&!/^\s*([-*_])(\s*\1){2,}\s*$/.test(L[i]))p.push(L[i++]);
    out.push("<p>"+p.map(x=>inline(x.trim())).join(p.some(x=>/\s{2}$/.test(x))?"<br>":" ")+"</p>");
  }
  return out.join("");
}
$("legend").innerHTML=[["pitch","Pitch"],["vote","Vote"],["plan","Leading"],["work","Work"],["critic","Checking"],["busy","Waiting for a busy model"]].map(([c,t])=>`<span><i class="${c}"></i>${t}</span>`).join("");

function reset(names=[]){
  S={names:[],lanes:{},leader:"",only:"",t:0,done:false,running:false,final:"",events:[],calls:0,thread:[],question:"",demo:false};names.forEach(lane);Stage.reset(names);
  $("feed").replaceChildren();$("log").hidden=$("answer").hidden=$("msg").hidden=$("all").hidden=$("checking").hidden=true;$("ideas").replaceChildren();$("ask").value="";past();$("feedtitle").textContent="What happened";draw();
}
function past(){$("thread").hidden=!S.thread.length;$("thread").innerHTML=S.thread.map(x=>`<details><summary>${esc(x.q)}</summary><div class="md">${md(x.a)}</div></details>`).join("")}
function begin(e){S.thread=e.thread||[];S.question=e.task||"";S.demo=!!e.demo;past()}
function lane(n){if(!S.lanes[n]){S.names.push(n);S.lanes[n]={blocks:[],what:"",pts:null,away:false};Stage.add(n)}return S.lanes[n]}
const close=(l,t)=>{const b=l.blocks.at(-1);if(b&&b.e==null)b.e=t};
const openB=l=>{const b=l.blocks.at(-1);return b&&b.e==null?b:null};
const stage=s=>s=="final revision"?"final":s;
const list=a=>a.length<3?a.join(" and "):a.slice(0,2).join(", ")+" and "+(a.length-2)+" more";
function sentence(){
  if(!S.names.length)return HOSTED?"Add your own API key under Models, or try the free demo.":"";
  if(!S.running)return S.note||(S.done?(S.leader?S.leader+" led this run.":""):S.names.length+" models ready.");
  const by={};S.names.forEach(n=>{const b=openB(S.lanes[n]);if(b&&b.k!="busy")(by[b.k]??=[]).push(n)});
  const k=["recheck","followups","final","plan","review","critic","work","vote","pitch","quick"].find(k=>by[k]);
  const slow=S.names.filter(n=>openB(S.lanes[n])?.k=="busy");
  return k?`${list(by[k])} ${by[k].length>1?"are":"is"} ${DOING[k]}.`:slow.length?`Waiting for ${list(slow)}, which ${slow.length>1?"are":"is"} busy.`:"Starting.";
}
function draw(){
  const box=$("lanes"),end=Math.max(S.t,8),order=S.leader?[S.leader,...S.names.filter(n=>n!=S.leader)]:S.names;
  order.forEach((n,i)=>{
    const l=S.lanes[n];let e=[...box.children].find(x=>x.dataset.n==n);
    if(!e){e=document.createElement("div");e.dataset.n=n;e.innerHTML='<button type="button" class="who"></button><div class="track"></div>';e.firstChild.onclick=()=>filter(S.only==n?"":n);box.append(e)}
    if(box.children[i]!=e)box.insertBefore(e,box.children[i]||null);
    e.className="lane"+(n==S.leader?" leader":"")+(l.away?" dim":"")+(S.only==n?" picked":"");
    const b=openB(l),sub=[n==S.leader?"Leader":"",l.pts!=null?l.pts+" points":"",n==S.leader?"":b?(b.k=="busy"?"busy, still trying":DOING[b.k]||""):l.what].filter(Boolean).join(", ");
    const h=esc(n)+(sub?`<small>${esc(sub)}</small>`:"");if(e.firstChild.innerHTML!=h)e.firstChild.innerHTML=h;
    const tr=e.lastChild;while(tr.children.length>l.blocks.length)tr.lastChild.remove();
    l.blocks.forEach((b,j)=>{let d=tr.children[j];if(!d){d=document.createElement("button");d.type="button";d.onclick=()=>{filter(n);if(b.item){b.item.open=true;b.item.scrollIntoView({block:"nearest",behavior:"smooth"})}};tr.append(d)}
      const w=((b.e??S.t)-b.s)/end*100,px=w/100*tr.clientWidth;d.className="b "+b.k+(b.e==null?" open":"")+(px<46?" tiny":"");d.style.left=b.s/end*100+"%";d.style.width=w+"%";
      d.textContent=LABEL[b.k]||b.k;d.title=`${n}: ${LABEL[b.k]||b.k}, ${Math.max(1,Math.round((b.e??S.t)-b.s))} s`});
  });
  [...box.children].forEach(e=>S.lanes[e.dataset.n]||e.remove());
  $("time").hidden=!S.names.some(n=>S.lanes[n].blocks.length);$("stage").classList.toggle("small",S.done&&!S.running&&S.names.length<8);
  const t=sentence();if($("now").textContent!=t)$("now").textContent=t;
}
function filter(n){
  S.only=n;$("all").hidden=!n;$("feedtitle").textContent=n?n:"What happened";
  [...$("feed").children].forEach(e=>e.hidden=!!n&&e.dataset.who!=n);draw();
}
function add(who,title,body,cls){
  const box=$("feed"),low=box.scrollHeight-box.scrollTop-box.clientHeight<60,e=document.createElement(body?"details":"p");
  $("log").hidden=false;e.dataset.who=who;e.className=cls||"";
  e.innerHTML=body?`<summary>${title}</summary><div class="md">${md(body)}</div>`:title;
  e.hidden=!!S.only&&S.only!=who;box.append(e);if(low)box.scrollTop=box.scrollHeight;return e;
}
function log({who,stage:st,text}){
  if(st=="level")return add("","The models "+esc(text));
  const l=lane(who),w="<strong>"+esc(who)+"</strong>",[kind,part]=st.split(" ");let it,k=kind;
  if(kind=="pitch"){Stage.pitch(who);it=add(who,w+" made its pitch",text)}
  else if(kind=="quick"){it=add(who,w+" "+esc(text));S.quick=who;Stage.flare(who)}
  else if(kind=="vote"){const to=S.names.filter(n=>text.startsWith(n+" - "))[0]||text.split(" - ")[0];l.what="liked "+to+" best";
    const pts={};for(const m of text.matchAll(/^\| (.+?) \|.*\| ([\d.]+) \|$/gm))if(S.lanes[m[1]])pts[m[1]]=+m[2];Stage.vote(who,Object.keys(pts).length?pts:{[to]:10});it=add(who,w+" liked <strong>"+esc(to)+"</strong> best",text.slice(to.length+3)||"No reason given.")}
  else if(kind=="leader"){S.leader=who;S.names.forEach(n=>S.lanes[n].what="");let p=null;try{p=JSON.parse(text.split("points: ")[1])}catch{}
    if(p)for(const n in p)if(S.lanes[n])S.lanes[n].pts=p[n];Stage.elect(who,p);return add(who,w+" was elected leader"+(p?` with ${p[who]} points`:""),"","won")}
  else if(kind=="plan"){S.leader=who;let a=[];try{a=JSON.parse(text)}catch{}
    Stage.lead(who);[...new Set(a.map(j=>j.worker))].forEach(n=>Stage.send(who,n));
    a.forEach(j=>{if(S.lanes[j.worker])S.lanes[j.worker].what="has part "+a.filter(x=>x.worker==j.worker).map(x=>x.id).join(", ")});
    it=add(who,w+` split the task into ${a.length} parts`,a.map(j=>`- **Part ${j.id}, ${j.worker}:** ${j.task}`).join("\n")||text)}
  else if(kind=="work"){l.what="finished part "+part;Stage.send(who,S.leader,"work");it=add(who,w+" finished part "+esc(part),text)}
  else if(kind=="review"){let r=null;try{r=JSON.parse(text)}catch{}
    it=r?add(who,w+" sent back part "+esc(Object.keys(r).join(", ")),Object.entries(r).map(([k,v])=>`**Part ${k}:** ${v}`).join("\n\n")):add(who,w+(text=="all approved"?" approved all the work":" could not finish the review, so the checkers will do it"))}
  else if(kind=="late"){l.away=false;l.what="joined as a checker";return add(who,w+" "+esc(text))}
  else if(kind=="draft"){k="final";Stage.flare(who);it=add(who,w+" has a draft ready",text)}
  else if(kind=="critic"){l.what="checked the draft";Stage.send(who,S.leader,"check");it=add(who,w+" checked the draft",text)}
  else if(kind=="recheck"){l.what="did a second check";Stage.send(who,S.leader,"check");it=add(who,w+(/^\W*OK\b/i.test(text)&&text.length<40?" did a second check and found nothing serious":" did a second check and found problems"),text)}
  else if(kind=="revised"){k="final";Stage.flare(who);it=add(who,w+" corrected the answer after the second check")}
  const b=l.blocks.findLast(b=>b.k==k&&!b.item);if(b)b.item=it;
}
function show(t){S.final=t;$("final").innerHTML=md(t);$("answer").hidden=false;$("copy").textContent="Copy"}
const took=s=>(s>59?Math.floor(s/60)+" min ":"")+s%60+" s";
function apply(e){
  if(e.type=="ping"){S.calls=e.calls;S.t=Math.max(S.t,e.t);return}
  if(e.t!=null)S.t=Math.max(S.t,e.t);
  if(e.type=="start"){reset();S.running=true;$("task").value=e.task;begin(e)}
  else if(e.type=="agents"){const o=S;reset(e.names);S.running=o.running;begin({thread:o.thread,task:o.question,demo:o.demo})}
  else if(e.type=="log")log(e);
  else if(e.type=="status"){const l=lane(e.who);close(l,S.t);if(e.state!="idle"){l.blocks.push({k:e.state=="busy"?"busy":stage(e.stage),s:S.t,e:null})}}
  else if(e.type=="out"){const l=lane(e.who);l.away=e.what=="not available";l.what=e.what;add(e.who,"<strong>"+esc(e.who)+"</strong> "+esc(e.text))}
  else if(e.type=="note"){const n=S.names.filter(n=>e.text.includes(n)).sort((a,b)=>b.length-a.length)[0]||"";add(n,esc(e.text))}
  else if(e.type=="followups")$("ideas").innerHTML=e.questions.map(q=>`<button type="button">${esc(q)}</button>`).join("");
  else if(e.type=="answer"){$("checking").hidden=true;show(e.final);if(e.waiting.length){$("checking").textContent=`You can read this now. ${list(e.waiting)} ${e.waiting.length>1?"are":"is"} still doing a second check, and the answer will update if they find a problem.`;$("checking").hidden=false}}
  else if(e.type=="done")end(e.final,e.seconds!=null?`Finished in ${took(e.seconds)} with ${e.calls} calls.`:"Finished.",e.waited);
  else if(e.type=="error"){fail(Error(e.text));stopLanes();S.note="Stopped."}
}
function stopLanes(){S.running=false;S.names.forEach(n=>close(S.lanes[n],S.t))}
function end(t,note,waited){stopLanes();S.done=true;S.note=note;$("checking").hidden=true;if(waited){$("checking").textContent=waited;$("checking").hidden=false}show(t);S.names.forEach(n=>{const l=S.lanes[n];if(S.quick&&S.quick!=n)l.what="not needed";else if(l.what=="running late"){l.away=true;l.what="did not answer in time"}});draw()}
async function api(path,body){
  const r=await fetch(HOSTED?"/":path,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(HOSTED?{action:path.slice(1),...body}:body)}:{});
  const d=await r.json().catch(()=>({error:"The site did not answer properly. Try again."}));if(!r.ok)throw Error(d.error);return d;
}
function fail(e){$("msg").textContent=e instanceof TypeError?(HOSTED?"Can't reach the site. Check your connection and try again.":"The swarm isn't running. Start it again in Terminal, then reload this page."):e.message;$("msg").hidden=false}
function busyUI(on){$("go").disabled=$("demo").disabled=$("askgo").disabled=on;$("find").disabled=on||testing;$("ideas").inert=on;$("stop").hidden=!on;if(!on)$("stop").disabled=false}
setInterval(()=>{if(S.running){S.t+=.25;draw()}},250);

/* The stage: every model is a light. Votes travel between them, and the lowest scores go dark
   until one is left. It plays its own queue, so a fast vote can still be watched. */
const Stage=(()=>{
  const cv=$("light"),g=cv.getContext("2d"),still=matchMedia("(prefers-reduced-motion: reduce)").matches;
  const ICE=[150,185,255],GOLD=[255,200,120],TEAL=[88,203,228],VIOLET=[179,155,255];
  let W=0,H=0,nodes=new Map(),beams=[],waves=[],q=[],until=0,leader="",votes=[],result=null,mute=false,dim=0,toDim=0,text="",last=0,named=true;
  const dust=Array.from({length:46},()=>[Math.random(),Math.random(),.3+Math.random()*.9,Math.random()*6]);
  const mix=(a,b,t)=>a+(b-a)*t,ease=t=>t<.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2,rgba=(c,a)=>`rgba(${c[0]|0},${c[1]|0},${c[2]|0},${Math.max(0,a)})`;
  const sprites={};
  function halo(c){const k=c.join();if(!sprites[k]){const s=document.createElement("canvas");s.width=s.height=256;const x=s.getContext("2d"),r=x.createRadialGradient(128,128,0,128,128,128);r.addColorStop(0,rgba(c,.95));r.addColorStop(.12,rgba(c,.5));r.addColorStop(.35,rgba(c,.14));r.addColorStop(1,rgba(c,0));x.fillStyle=r;x.fillRect(0,0,256,256);sprites[k]=s}return sprites[k]}
  function size(){const b=cv.parentElement.getBoundingClientRect(),d=Math.min(devicePixelRatio||1,2);W=b.width;H=b.height;if(cv.width!=Math.round(W*d)||cv.height!=Math.round(H*d)){cv.width=Math.round(W*d);cv.height=Math.round(H*d)}g.setTransform(d,0,0,d,0,0);place()}
  const centre=()=>[W/2,(H-84)*.5+4];
  function place(snap){
    const ring=[...nodes.keys()].filter(n=>n!=leader),[cx,cy]=centre(),rx=Math.min(W*.36,430),ry=Math.max(60,(H-84)/2-54);
    const half=Math.ceil(ring.length/2);
    ring.forEach((n,i)=>{let a=-Math.PI/2+(ring.length%2?0:Math.PI/ring.length)+i*2*Math.PI/ring.length;const o=nodes.get(n);
      if(leader){const left=i>=half,k=left?ring.length-half:half,j=left?i-half:i,v=k>1?-1+2*j/(k-1):0;a=v*(k>3?1.12:.8);if(left)a=Math.PI-a}  // keep the middle clear for the leader
      o.tx=cx+rx*Math.cos(a);o.ty=cy+ry*Math.sin(a)});
    if(leader&&nodes.has(leader)){const o=nodes.get(leader);o.tx=cx;o.ty=cy-6}
    nodes.forEach(o=>{if(snap||still||o.x==null){o.x=o.tx;o.y=o.ty}});
  }
  function caption(t){if(t==text)return;text=t;$("cap").innerHTML=t.split(" ").map((w,i)=>`<span style="--i:${i}">${esc(w)} </span>`).join("");[...$("cap").children].forEach((s,i)=>s.style.animationDelay=i*55+"ms")}
  const node=n=>{if(!nodes.has(n)){nodes.set(n,{x:null,y:null,glow:0,tg:.2,a:0,ta:.75,ring:0,tr:0,pts:null,shown:0,col:ICE,seed:Math.random()*9});place()}return nodes.get(n)};
  const push=(dur,run)=>{if(mute)return;if(still){run();return paint()}q.push({dur,run})};
  const beam=(from,to,col,power=1,hit)=>{if(still||!nodes.has(from)||!nodes.has(to)){hit?.();return}beams.push({from,to,col,power,hit,t:0,dur:.85})};
  const wave=(n,col)=>{const o=nodes.get(n);if(o&&!still)waves.push({o,col,t:0})};
  const gauge=(o,p)=>{o.pts=(o.pts||0)+p;o.tr=Math.min(1,o.pts/16)};
  function ballot(v){
    push(Math.max(750,Math.min(1350,9000/Math.max(3,nodes.size))),()=>{
      toDim=1;nodes.forEach(o=>{o.tg=.22});const me=nodes.get(v.who);if(me){me.tg=1;wave(v.who,ICE)}
      caption(`${v.who} votes.`);const top=Math.max(...Object.values(v.points));
      Object.entries(v.points).forEach(([n,p])=>beam(v.who,n,ICE,.35+.9*p/top,()=>{const o=nodes.get(n);if(o){gauge(o,p);o.glow=Math.min(1.3,o.glow+.25+.5*p/top)}}))});
  }
  function verdict(who,totals){
    const rank=totals?Object.keys(totals).filter(n=>nodes.has(n)).sort((a,b)=>totals[a]-totals[b]):[],lose=rank.filter(n=>n!=who);
    push(1150,()=>{toDim=1;caption("The votes are in.");nodes.forEach((o,n)=>{o.tg=totals&&!(n in totals)?.08:.5;if(totals&&n in totals){o.pts=totals[n];o.tr=Math.min(1,o.pts/16)}})});
    lose.forEach(n=>push(Math.max(260,Math.min(620,2400/lose.length)),()=>{const o=nodes.get(n);o.tg=.03;o.ta=.3}));
    push(1000,()=>{const o=node(who);o.col=GOLD;o.tg=1.5;o.glow=1.5;o.ta=1;wave(who,GOLD);caption(who)});
    push(2300,()=>{leader=who;place();wave(who,GOLD);caption(totals?`${who} leads with ${totals[who]} points.`:`${who} leads the team.`)});
    push(0,()=>{toDim=0;nodes.forEach((o,n)=>{o.ta=.8;o.tg=n==who?.8:.25})});
  }
  function step(dt){
    const k=1-Math.exp(-dt*5),slow=1-Math.exp(-dt*2.6);dim=mix(dim,toDim,k);
    nodes.forEach(o=>{o.x=mix(o.x,o.tx,slow);o.y=mix(o.y,o.ty,slow);o.glow=mix(o.glow,o.tg,k);o.a=mix(o.a,o.ta,k);o.ring=mix(o.ring,o.tr,k);if(o.pts!=null)o.shown=mix(o.shown,o.pts,k)});
    beams.forEach(b=>{b.t+=dt/b.dur;if(b.t>=.86&&!b.done){b.done=true;b.hit?.()}});beams=beams.filter(b=>b.t<1.3);
    waves.forEach(w=>w.t+=dt/1.3);waves=waves.filter(w=>w.t<1);
  }
  const spot=(b,p)=>{const A=nodes.get(b.from),B=nodes.get(b.to);if(!A||!B)return[0,0];const[cx,cy]=centre(),mx=mix((A.x+B.x)/2,cx,.55),my=mix((A.y+B.y)/2,cy,.55),u=1-p;return[u*u*A.x+2*u*p*mx+p*p*B.x,u*u*A.y+2*u*p*my+p*p*B.y]};
  function paint(now=0){
    if(!W)return;g.clearRect(0,0,W,H);const small=W<600,s=now/1000,[cx,cy]=centre();
    g.globalCompositeOperation="lighter";
    if(!still)dust.forEach(([x,y,r,p])=>{g.fillStyle=rgba(ICE,.10+.10*Math.sin(s*.6+p));g.beginPath();g.arc(((x+s*.0025*r)%1)*W,y*H,r,0,7);g.fill()});
    [1,.66].forEach((f,i)=>{g.strokeStyle=rgba(ICE,(.13-.04*i)*(1-dim*.5));g.lineWidth=1;g.setLineDash(i?[2,9]:[]);g.lineDashOffset=-s*6;g.beginPath();g.ellipse(cx,cy,Math.min(W*.36,430)*f,Math.max(60,(H-84)/2-54)*f,0,0,7);g.stroke()});g.setLineDash([]);
    beams.forEach(b=>{const head=ease(Math.min(1,b.t)),fade=b.t>1?1-(b.t-1)/.3:1,N=26,len=.42;
      for(let i=0;i<N;i++){const p0=head-len*(i+1)/N,p1=head-len*i/N;if(p1<=0)break;const[a,c]=spot(b,Math.max(0,p0)),[d,e]=spot(b,p1),f=1-i/N;g.strokeStyle=rgba(b.col,f*f*.8*b.power*fade);g.lineWidth=(.8+4*f)*b.power;g.lineCap="round";g.beginPath();g.moveTo(a,c);g.lineTo(d,e);g.stroke()}
      const[x,y]=spot(b,head),r=44*b.power*fade;g.globalAlpha=fade;g.drawImage(halo(b.col),x-r,y-r,2*r,2*r);g.globalAlpha=1});
    waves.forEach(w=>{const t=1-Math.pow(1-w.t,3),r=16+t*(small?120:190);g.strokeStyle=rgba(w.col,.55*(1-w.t));g.lineWidth=1.4*(1-w.t)+.3;g.beginPath();g.arc(w.o.x,w.o.y,r,0,7);g.stroke()});
    nodes.forEach((o,n)=>{
      const lead=n==leader,R=(small?9:15)*(lead?1.7:1),breathe=still?0:Math.sin(s*1.7+o.seed)*.05,gl=Math.max(0,o.glow+breathe),a=o.a,y=o.y+(still?0:Math.sin(s*.8+o.seed)*2.2),x=o.x,h=R*(5+gl*7);
      g.globalAlpha=Math.min(1,a*(.3+.7*Math.min(1,gl)));g.drawImage(halo(o.col),x-h,y-h,2*h,2*h);g.globalAlpha=1;
      const c=g.createRadialGradient(x,y,0,x,y,R);c.addColorStop(0,`rgba(255,255,255,${a*(.35+.65*Math.min(1,gl))})`);c.addColorStop(.55,rgba(o.col,a*(.3+.5*Math.min(1,gl))));c.addColorStop(1,rgba(o.col,0));g.fillStyle=c;g.beginPath();g.arc(x,y,R,0,7);g.fill();
      g.lineWidth=1;g.strokeStyle=rgba(o.col,a*.3);g.beginPath();g.arc(x,y,R+10,0,7);g.stroke();
      if(o.ring>.01){g.lineWidth=2.4;g.lineCap="round";g.strokeStyle=rgba(o.col,a*.95);g.beginPath();g.arc(x,y,R+10,-Math.PI/2,-Math.PI/2+o.ring*Math.PI*2);g.stroke()}
    });
    g.globalCompositeOperation="source-over";g.textAlign="center";g.textBaseline="top";
    if(named)nodes.forEach((o,n)=>{const lead=n==leader,R=(small?9:15)*(lead?1.7:1),y=o.y+R+18,max=small?86:170,f=small?12:lead?16:14;g.font=`500 ${f}px "Avenir Next",Avenir,"Segoe UI",Ubuntu,sans-serif`;
      let t=n;while(g.measureText(t).width>max&&t.length>4)t=t.slice(0,-2);if(t!=n)t+="…";g.fillStyle=lead?rgba(GOLD,o.a+.2):`rgba(233,238,255,${Math.min(1,o.a+.1)})`;g.fillText(t,o.x,y);
      if(o.pts!=null){g.font=`400 ${f-1}px "Avenir Next",Avenir,"Segoe UI",Ubuntu,sans-serif`;g.fillStyle=`rgba(170,186,228,${Math.min(1,o.a+.1)})`;g.fillText(o.shown.toFixed(1),o.x,y+f+4)}});
  }
  const busy=()=>q.length>0||performance.now()<until;
  function frame(now){
    const dt=Math.min(.05,(now-last)/1000||0);last=now;
    while(q.length&&now>=until){const it=q.shift();it.run();until=now+it.dur}
    step(dt);const r=cv.getBoundingClientRect();if(r.bottom>0&&r.top<innerHeight)paint(now);
    const b=busy()&&toDim>0;$("scene").hidden=still||!(b||(result&&!S.running&&!busy()));const t=b?"Skip the vote":"Watch the vote again";if($("scene").textContent!=t)$("scene").textContent=t;
    if(!busy())sync();requestAnimationFrame(frame);
  }
  /* what each light does between scenes, taken from the live state */
  function sync(){
    toDim=0;caption(sentence());
    S.names.forEach(n=>{const o=nodes.get(n);if(!o)return;const b=openB(S.lanes[n]);o.tg=b?(b.k=="busy"?.12+.1*Math.abs(Math.sin(performance.now()/500)):.95):n==leader?.6:S.done?.4:.24;o.ta=S.lanes[n].away?.35:n==leader?1:.85;if(n!=leader)o.col=b&&b.k=="work"?TEAL:b&&["critic","recheck"].includes(b.k)?VIOLET:ICE});
  }
  function watch(){
    if(!result)return;const r=result,v=votes;q=[];until=0;beams=[];leader="";nodes.forEach((o,n)=>{o.pts=null;o.shown=o.tr=0;o.col=ICE;o.tg=.25;o.ta=n in(r.totals||{})?.85:.3});place();
    push(1300,()=>{toDim=1;caption("Names are hidden. Each model scores the others.")});v.forEach(ballot);verdict(r.who,r.totals);
  }
  function skip(){q=[];until=0;beams=[];if(result){leader=result.who;const o=node(leader);o.col=GOLD;if(result.totals)Object.entries(result.totals).forEach(([n,p])=>{const x=nodes.get(n);if(x){x.pts=x.shown=p;x.tr=Math.min(1,p/16)}})}place();toDim=0}
  $("scene").onclick=()=>busy()?skip():watch();
  return{size,caption,busy,skip,quiet:f=>{mute=true;f();mute=false;skip()},
    reset(names){const keep=nodes;nodes=new Map();beams=[];waves=[];q=[];until=0;leader="";votes=[];result=null;toDim=0;named=names.length>0;
      (names.length?names:["1","2","3","4","5"]).forEach(n=>{const o=node(n);if(keep.has(n)){const k=keep.get(n);o.x=k.x;o.y=k.y;o.a=k.a}});place()},
    add(n){node(n)},
    pitch(n){if(mute)return;push(180,()=>{const o=nodes.get(n);if(o){o.glow=1.2;wave(n,ICE)}})},
    vote(who,points){node(who);if(!votes.length)push(1300,()=>{toDim=1;caption("Names are hidden. Each model scores the others.")});const v={who,points};votes.push(v);ballot(v)},
    elect(who,totals){node(who);result={who,totals};verdict(who,totals)},
    lead(who){node(who);if(result&&result.who!=who)result={who,totals:result.totals};push(0,()=>{if(leader&&leader!=who)nodes.get(leader).col=ICE;leader=who;nodes.get(who).col=GOLD;place()})},
    send(from,to,kind){push(140,()=>beam(from,to,{work:TEAL,check:VIOLET}[kind]||GOLD,.9,()=>{const o=nodes.get(to);if(o)o.glow=Math.min(1.4,o.glow+.35)}))},
    flare(n){push(200,()=>{const o=node(n);o.glow=1.5;wave(n,n==leader?GOLD:ICE)})},
    start(){size();place(true);new ResizeObserver(()=>{size();if(still)paint()}).observe(cv.parentElement);if(still){setInterval(()=>{sync();skip();step(1);paint();$("scene").hidden=true},400)}else requestAnimationFrame(frame)}};
})();

/* saved in this browser, for the hosted site */
const box={get(k,d){try{return JSON.parse(localStorage.getItem("swarm-"+k))??d}catch{return d}},set(k,v){try{localStorage.setItem("swarm-"+k,JSON.stringify(v));return true}catch{return false}}};
const START=__AGENTS__,mine=()=>box.get("agents",START),keys=()=>box.get("keys",{});

async function poll(){
  try{const d=await api(`/state?job=${seen.job}&since=${seen.n}`);
    if(!online){online=true;$("msg").hidden=true}
    if(d.running)playing=0;
    if(!playing){const first=seen.job==0&&!d.running;if(d.events.length&&!first){d.events.forEach(apply);if(d.running)S.t=Math.max(S.t,d.t);draw();if(["done","error"].includes(d.events.at(-1).type))runs()}
      seen={job:d.job,n:d.from+d.events.length};busyUI(d.running)}
  }catch(e){if(online){online=false;fail(e)}}
  setTimeout(poll,500);
}
async function stream(body){
  live=new AbortController();busyUI(true);let last="",events=[];
  try{
    const r=await fetch("/",{method:"POST",signal:live.signal,headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"run",...body})});
    if(!r.ok)throw Error((await r.json().catch(()=>({}))).error||"The site is busy. Try again in a minute.");
    const rd=r.body.pipeThrough(new TextDecoderStream()).getReader();let buf="";
    for(;;){const{value,done}=await rd.read();if(done)break;buf+=value;const L=buf.split("\n");buf=L.pop();for(const x of L)if(x){const e=JSON.parse(x);apply(e);last=e.type;if(e.type!="ping")events.push(e)}draw()}
    if(last!="done"&&last!="error"){if(S.final)end(S.final,"Finished.","The connection closed before the second check was done.");else throw Error("The connection closed before the team finished. Try Fast mode.")}
  }catch(e){stopLanes();S.note="Stopped.";fail(e.name=="AbortError"?Error("You stopped this run."):e)}
  if(S.final&&events.length){const d=new Date(),id=d.toISOString();let a=[{id,title:body.task,demo:body.demo,events,final:S.final},...box.get("runs",[])].slice(0,15);while(a.length&&!box.set("runs",a))a.pop();runs()}
  live=null;busyUI(false);draw();
}
async function run(demo,question){
  playing=0;$("msg").hidden=true;const thread=question?[...S.thread,{q:S.question,a:S.final}].slice(-3):[],task=question||$("task").value.trim()||(demo?"Plan a hackathon for 100 students":"");
  if(!task){fail(Error("Write a task first."));return $("task").focus()}
  const mode=$("mode").value;
  if(!HOSTED)return api("/run",{task,demo,mode,thread}).catch(fail);
  const k=keys(),agents=mine().filter(a=>!a.off&&k[a.from]).map(({name,model,from})=>({name,model,from}));
  if(!demo&&agents.length<2){panel(true);return fail(Error("Real runs need at least 2 models. Add your own API key under Models, or try the free demo."))}
  stream({task,demo,mode,thread,agents:demo?[]:agents,keys:demo?{}:k});
}
/* older runs have no timings, so spread their steps out evenly */
function timed(ev){
  if(ev.some(e=>e.t!=null))return ev;
  const kindOf=e=>({draft:"final",leader:"",level:"",late:"",revised:"final"})[e.stage.split(" ")[0]]??e.stage.split(" ")[0];
  const out=[];let t=0;
  for(let i=0;i<ev.length;){const k=kindOf(ev[i]);if(!k){out.push({...ev[i++],t});continue}
    const g=[];while(i<ev.length&&kindOf(ev[i])==k&&!g.some(x=>x.who==ev[i].who))g.push(ev[i++]);
    g.forEach(e=>out.push({type:"status",who:e.who,state:"working",stage:k,t}));t+=4;g.forEach(e=>out.push({type:"status",who:e.who,state:"idle",t},{...e,t}))}
  return out;
}
async function openRun(id,replay){
  if(!$("stop").hidden)return fail(Error("Wait for this run to finish, or stop it first."));
  const me=playing=Date.now();let d;
  try{d=HOSTED?box.get("runs",[]).find(r=>r.id==id):await api("/runs/"+id)}catch(e){return fail(e)}
  if(!d||me!=playing)return;
  const ev=timed(d.events).filter(e=>!["done","error","answer","start"].includes(e.type)),total=ev.at(-1)?.t||1;
  const st=d.events.find(e=>e.type=="start")||{task:d.task??d.title??"",demo:d.demo},names=d.events.find(e=>e.type=="agents")?.names||d.names||[];
  reset(names);$("task").value=st.task;begin(st);
  if(!replay){Stage.quiet(()=>{ev.forEach(apply);end(d.final,"")});return $("answer").scrollIntoView({behavior:"smooth",block:"start"})}
  $("stage").scrollIntoView({behavior:"smooth",block:"center"});$("msg").textContent="Replaying a past run. No calls are being used.";$("msg").hidden=false;
  const speed=Math.max(1,total/34),t0=performance.now();let i=0;S.running=true;const keep=()=>{S.running=true};
  while(i<ev.length){if(me!=playing)return;const t=(performance.now()-t0)/1000*speed;while(i<ev.length&&(ev[i].t||0)<=t){const m=$("msg").textContent;apply(ev[i++]);keep();$("msg").textContent=m;$("msg").hidden=false}S.t=Math.max(S.t,Math.min(t,total));draw();await new Promise(r=>setTimeout(r,120))}
  $("msg").hidden=true;end(d.final,"Replay finished.");
}
async function runs(){
  const a=HOSTED?box.get("runs",[]):await api("/runs").catch(()=>[]);
  const when=id=>{const m=id.match(/^(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)/);return(m?new Date(m[1],m[2]-1,m[3],m[4],m[5]):new Date(id)).toLocaleString([],{dateStyle:"medium",timeStyle:"short"})};
  $("runs").innerHTML=a.map(r=>`<li><div><strong>${esc(r.title||"Untitled")}</strong><small>${when(r.id)}${r.demo?", demo":""}</small></div><button data-id="${esc(r.id)}" class="text">Open</button><button data-id="${esc(r.id)}" class="text" data-play="1">Replay</button></li>`).join("")||"<li>Your finished runs will appear here.</li>";
}
const LINKS={Google:"https://aistudio.google.com/apikey",Groq:"https://console.groq.com/keys",Mistral:"https://console.mistral.ai/api-keys",OpenRouter:"https://openrouter.ai/settings/keys",NVIDIA:"https://build.nvidia.com/settings/api-keys",ChatGPT:"https://platform.openai.com/api-keys",Claude:"https://platform.claude.com/settings/keys",DeepSeek:"https://platform.deepseek.com/api_keys",Grok:"https://console.x.ai"};
const PAID=["ChatGPT","Claude","DeepSeek","Grok"],picked=()=>document.querySelector("#provider input:checked")?.value||"Google";
const NOTE={ChatGPT:"This costs money: you need API credit, and a ChatGPT Plus subscription doesn't include it. A low-cost model is added unless you type a name.",Claude:"This costs money: you need API credit. A low-cost model is added unless you type a name.",DeepSeek:"This costs money: you need API credit.",Grok:"This costs money: you need API credit. Grok is from xAI, not the same as Groq.",Mistral:"Free plan, no card needed when last checked.",OpenRouter:"One key opens many free models, but only 50 free requests a day in total.",NVIDIA:"Free to try. Has open models from many companies."};
let T={agents:[],providers:[]};
async function team(first){
  if(HOSTED){const k=keys();T={agents:mine().filter(a=>k[a.from]).map(a=>({...a,on:!a.off})),providers:Object.keys(LINKS).map(n=>({name:n,key:!!k[n]}))}}
  else T=await api("/team").catch(()=>T);
  const on=T.agents.filter(a=>a.on);if(T.error)fail(Error(T.error));
  $("toggle").textContent=`Models (${on.length})`;
  $("agents").innerHTML=T.agents.map(a=>`<li><label title="${esc(a.model)}"><input type="checkbox" data-n="${esc(a.name)}"${a.on?" checked":""}>${esc(a.name)}<small>${esc(a.from)}</small></label></li>`).join("");
  const now=picked(),chip=p=>`<label><input type="radio" name="provider" value="${p.name}"${p.name==now?" checked":""}><span${p.key?' class="has"':""}>${p.name}</span></label>`,row=(t,f)=>`<div><b>${t}</b>${T.providers.filter(f).map(chip).join("")}</div>`;
  $("provider").innerHTML=row("Free plans",p=>!PAID.includes(p.name))+row("Paid",p=>PAID.includes(p.name));
  if(!S.done&&!S.running&&!S.t)reset(on.map(a=>a.name));hint();
}
function hint(){const p=picked(),has=T.providers.find(x=>x.name==p)?.key;
  $("key").placeholder=has?"Key already saved. Leave empty to use it":"Paste your "+p+" key";
  $("hint").innerHTML=(has?"":`<a href="${LINKS[p]||"#"}" target="_blank" rel="noopener noreferrer">Get a ${p} key</a>. `)+(has&&!PAID.includes(p)?"":(NOTE[p]||"")+" ")+(HOSTED?"Your key is saved in this browser only. It is sent through this site to "+p+" when you run a task, and the site doesn't store it. Don't use a shared computer. "+(has?'<button type="button" class="text" id="forget">Remove this key</button>':""):"The key is saved only in the .env file on this computer.");
  if($("forget"))$("forget").onclick=()=>{const k=keys();delete k[p];box.set("keys",k);team()}}
function panel(on){$("models").hidden=!on;$("toggle").setAttribute("aria-expanded",on)}
$("toggle").onclick=()=>panel($("models").hidden);
let testing="";
$("provider").onchange=()=>{if(!testing)$("found").textContent="";hint()};
$("agents").onchange=async e=>{const name=e.target.dataset.n,off=!e.target.checked;if(HOSTED)box.set("agents",mine().map(a=>a.name==name?{...a,off}:a));else try{await api("/models",{name,off})}catch(x){fail(x)}team()};
$("add").onsubmit=async e=>{e.preventDefault();const b=$("find"),provider=picked(),model=$("wanted").value.trim();
  const typed=$("key").value.trim();testing=provider;b.disabled=true;b.textContent="Testing";$("found").textContent=`Testing ${provider} models. This takes up to a minute and a half. You can add the next key when it's done.`;
  try{const key=typed||(HOSTED?keys()[provider]||"":"");const d=await api("/models",HOSTED?{provider,key,model,agents:mine().map(({name,model})=>({name,model}))}:{provider,key,model});if($("key").value.trim()==typed)$("key").value=$("wanted").value="";
    if(HOSTED){box.set("keys",{...keys(),[provider]:key});box.set("agents",[...mine(),...d.entries.map(a=>({name:a.name,model:a.model,from:provider}))])}
    $("found").textContent=provider+": "+(d.added.length?"added "+d.added.join(" and ")+".":"no new models passed the test.")+(d.notes.length?" Not added: "+d.notes.join("; ")+".":"")}
  catch(x){$("found").textContent=x instanceof TypeError?"Can't connect. Try again.":x.message}
  testing="";b.textContent="Find models";b.disabled=S.running;team()};
$("form").onsubmit=e=>{e.preventDefault();run(false)};$("demo").onclick=()=>run(true);
$("stop").onclick=()=>{$("stop").disabled=true;if(HOSTED)live?.abort();else api("/stop",{task:""}).catch(fail)};
$("all").onclick=()=>filter("");
const follow=q=>{if(!q)return $("ask").focus();run(S.demo,q);$("stage").scrollIntoView({behavior:"smooth",block:"center"})};
$("follow").onsubmit=e=>{e.preventDefault();follow($("ask").value.trim())};
$("ideas").onclick=e=>{const b=e.target.closest("button");if(b)follow(b.textContent)};
$("copy").onclick=()=>navigator.clipboard.writeText(S.final).then(()=>$("copy").textContent="Copied");
$("runs").onclick=e=>{const b=e.target.closest("button");if(b)openRun(b.dataset.id,b.dataset.play)};
$("task").onkeydown=e=>{if(e.key=="Enter"&&(e.metaKey||e.ctrlKey)&&!$("go").disabled)run(false)};
addEventListener("resize",()=>draw());
(async()=>{Stage.start();reset();await team(true);runs();if(!HOSTED)poll()})();
</script>
</body>
</html>"""


# Vercel Web Analytics: counts visits to the hosted site, without cookies
COUNTER = """<script>window.va=window.va||function(){(window.vaq=window.vaq||[]).push(arguments)}</script>
<script defer src="/_vercel/insights/script.js"></script>
"""


def page(hosted):
    agents = [] if not hosted else [
        {"name": a["name"], "model": a["model"], "from": name}
        for a in config() for name, (_, env) in PROVIDERS.items() if env == a["key_env"]]
    return PAGE.replace("__HOSTED__", json.dumps(hosted)).replace(
        "__AGENTS__", json.dumps(agents)).replace("__COUNTER__", COUNTER if hosted else "")


# ---------- hosted site (Vercel) ----------
# Visitors bring their own keys. Keys arrive with each request, go to a separate process for that
# run and are never written down.

TIME_LIMIT = 280  # the host stops a request after 300 seconds


def check_team(data):
    """Visitors choose models, but only from the known providers."""
    agents, keys = [], {}
    for a in (data.get("agents") or [])[:10]:
        name, model, maker = str(a["name"])[:60].strip(), str(a["model"]), a["from"]
        key = str((data.get("keys") or {}).get(maker, ""))
        if not (re.fullmatch(r"[\w./:@ ()-]+", name) and re.fullmatch(r"[\w./:@-]{1,120}", model)
                and re.fullmatch(r"[\w.:-]{10,300}", key)):
            raise ValueError("One of the models or keys is not valid. Check them under Models.")
        base, env = PROVIDERS[maker]
        keys[env] = key
        agents.append({"name": name, "model": model, "base_url": base, "key_env": env,
                       "token_param": token_param(maker)})
    if len({a["name"] for a in agents}) != len(agents):
        raise ValueError("Two models have the same name.")
    return agents, keys


def worker():
    """One run in its own process: the job comes in on stdin, events go out on stdout."""
    job = json.loads(sys.stdin.read())
    os.chdir(tempfile.mkdtemp())
    os.environ.update(job["keys"])
    Job.worker, Job.agents, Job.begin, Job.running = True, job["agents"], time.time(), True
    run = Job.run = LiveRun(swarm.MAX_CALLS)
    emit(type="start", task=job["task"], demo=job["demo"], thread=job["thread"])

    def keep_alive():
        while Job.running:
            time.sleep(3)
            emit(type="ping", calls=run.calls)
            if time.time() - Job.begin > TIME_LIMIT:
                text = Job.answer or run.draft
                if text:
                    emit(type="done", final=text, calls=run.calls, seconds=TIME_LIMIT, waited=
                         "This site stops runs after 5 minutes, so the last check was not finished.")
                else:
                    emit(type="error", text="This took longer than the 5 minutes this site allows. "
                         "Try Fast mode or a smaller task.")
                os._exit(0)
    threading.Thread(target=keep_alive, daemon=True).start()
    work(job["task"], job["demo"], job["mode"], run, job["thread"])
    os._exit(0)


def stream(job):
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        child.stdin.write(json.dumps(job).encode())
        child.stdin.close()
        yield from iter(child.stdout.readline, b"")
    finally:
        child.kill()  # the visitor pressed Stop or left
        child.wait()


def hosted(environ, start_response):
    def answer(status, body, kind="application/json"):
        start_response(status, [
            ("Content-Type", kind + "; charset=utf-8"), ("Cache-Control", "no-store"),
            ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src "
             "'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'")])
        return body if not isinstance(body, (str, dict)) else [
            (body if isinstance(body, str) else json.dumps(body)).encode()]

    if environ["REQUEST_METHOD"] in ("GET", "HEAD"):
        return answer("200 OK", page(True), "text/html")
    origin = urlparse(environ.get("HTTP_ORIGIN", "")).netloc
    if environ["REQUEST_METHOD"] != "POST" or environ.get("CONTENT_TYPE") != "application/json" or (
            origin and origin not in (environ.get("HTTP_HOST"), environ.get("HTTP_X_FORWARDED_HOST"))):
        return answer("403 Forbidden", {"error": "Not allowed"})
    try:
        size = int(environ.get("CONTENT_LENGTH") or 0)
        if size > 60_000:
            raise ValueError("That task is too long.")
        data = json.loads(environ["wsgi.input"].read(size))
        if data.get("action") == "models":
            key = str(data.get("key") or "").strip()
            if data.get("provider") not in PROVIDERS or not re.fullmatch(r"[\w.:-]{10,300}", key):
                raise ValueError("That doesn't look like a key. Copy it again without spaces.")
            have = [{"name": str(a["name"]), "model": str(a["model"])} for a in data["agents"][:40]]
            result = find_models(data["provider"], key, have, wanted_model(data))
            return answer("400 Bad Request" if "error" in result else "200 OK", result)
        task, demo = str(data.get("task") or "").strip()[:8000], bool(data.get("demo"))
        thread = clean_thread(data.get("thread"))
        agents, keys = ([], {}) if demo else check_team(data)
        if not task or not demo and len(agents) < 2:
            raise ValueError("Write a task and switch on at least 2 models.")
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        text = str(e) if type(e) is ValueError else "Something in that request was not valid."
        return answer("400 Bad Request", {"error": text})
    mode = data.get("mode") if data.get("mode") in ("fast", "careful") else "auto"
    return answer("200 OK", stream({"task": task, "demo": demo, "mode": mode, "agents": agents,
                                    "keys": keys, "thread": thread}), "application/x-ndjson")


def main():
    for port in range(8765, 8785):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit("No free port. Close other copies of this program and try again.")
    address = f"http://127.0.0.1:{port}"
    print(f"Swarm is open at {address}\nKeep this window open. Press Control + C to quit.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, webbrowser.open, [address]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClosed.")


if __name__ == "__main__":
    worker() if "--worker" in sys.argv else main()
