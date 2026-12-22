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
import sys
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
HEADING = re.compile(r"^## (pitch|vote|leader|plan|work \S+|level|review|draft|critic|late): (.+)$", re.M)


class Job:
    """The run in progress and everything that has happened in it."""
    lock = threading.Lock()
    number, events, running, run, stopped = 0, [], False, None, False


def emit(**event):
    with Job.lock:
        Job.events.append(event)


def show(*args, **kwargs):
    """Replaces print inside the swarm: still prints, and tells the page."""
    builtins.print(*args, **kwargs)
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
        self.late, self.workers, self.over = [], [], False

    def join(self, agent):
        """A slow agent has arrived: it can check the draft and take over failed work."""
        if self.over:
            return
        agent.late = True
        self.late.append(agent)
        self.workers.append(agent)
        self.log(agent.name, "late", "arrived late and joined as a checker")

    def log(self, who, stage, text):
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
    out = False

    def ask(self, system, user):
        care = self.run.care
        stage = re.match(r"STAGE: ([A-Z]+)", system)
        if care["brief"] and stage:
            system += " " + BRIEF.get(stage[1], "")
        quick = stage and stage[1] in ("PITCH", "VOTE")
        patient = stage and stage[1] == "PITCH"  # nobody waits for a late pitch, so keep trying
        tries = 6 if patient else 3
        data = {"model": self.model, self.token_param: 3000 if care["think"] or quick else 4000,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        if care["think"] or quick:
            data["reasoning_effort"] = "low"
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
        raise swarm.AgentFailed(f"{self.name}: {error}")


class FakeAgent(swarm.DemoAgent):
    """Free pretend agent that also knows the new way of voting."""
    out = False

    def ask(self, system, user):
        reply = super().ask(system, user)
        if "STAGE: PITCH" in system:
            return "DIFFICULTY: 3\n" + reply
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
            need, patience = len(agents), 180
            if mode == "fast":
                need, patience = 3, 20
            elif mode == "auto":
                easy = len(ready) >= 3 and middle([d for *_, d in ready]) <= 2
                patience = 15 if easy else 60
            if len(ready) >= need or len(ready) >= 2 and time.time() - begin > patience:
                break
            change.wait(1)
        pitches, started = list(ready), True
        for a in agents:
            if a not in finished:
                emit(type="out", who=a.name, what="running late",
                     text="is slow today. The others are starting, and it will join when it answers")
    if Job.stopped:
        raise swarm.BudgetExceeded()
    if len(pitches) < 2:
        raise SystemExit("Fewer than 2 agents answered. Wait a minute, then run it again.")
    level = middle([d for *_, d in pitches])
    run.care = (SIMPLE if mode == "fast" else HARD if mode == "careful" else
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
}
FIRST = {"Google": r"gemini-[\d.]+-flash(-lite)?$", "Mistral": r"mistral-(medium|small|large)-latest$",
         "NVIDIA": r"(gpt-oss|instruct|nemotron|deepseek|kimi|glm|minimax)"}
NOT_CHAT = re.compile(r"embed|whisper|tts|speech|audio|guard|safety|image|video|vision|ocr|rerank|"
                      r"moderation|parse|reward|translate|detect|live|allam|-vl|content", re.I)
finding = threading.Lock()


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


def find_models(provider, key):
    """Test chat models from one provider and add up to 2 that follow instructions."""
    base, key_env = PROVIDERS[provider]
    swarm.load_env()
    new_key, key = bool(key), key or os.environ.get(key_env, "")
    if not key:
        return {"error": f"Paste your {provider} key first."}
    listing, status, error = fetch(base + "/models", key)
    if status in (400, 401, 403):
        return {"error": f"{provider} did not accept this key. Copy it again and check that nothing is missing."}
    if not listing:
        return {"error": f"Could not reach {provider}: {error.replace(key, '...')}"}
    agents = config()
    have = {a["model"].removeprefix("models/") for a in agents}
    ids = [m["id"].removeprefix("models/") for m in listing.get("data") or []]
    ids = [i for i in ids if i not in have and not NOT_CHAT.search(i)
           and (provider != "OpenRouter" or i.endswith(":free"))]
    if provider in FIRST:
        ids = [i for i in ids if re.search(FIRST[provider], i)]
    if provider == "Google":
        ids.sort(reverse=True)  # newest first
    added, notes, makers = [], [], set()
    for model in ids:
        maker = model.split("/")[0] if "/" in model and provider != "Groq" else model
        if len(added) == 2 or len(notes) == 8:
            break
        if maker in makers:
            continue
        builtins.print(f"Testing {model} ...")
        reply, status, error = fetch(base + "/chat/completions", key, {
            "model": model, "max_tokens": 3000, "messages": [{"role": "user", "content":
            'A pen costs 12 rupees and a book costs 40. What do 3 pens and 1 book cost? '
            'Reply only with JSON: {"total": <number>}'}]})
        if status == 401:
            return {"error": f"{provider} did not accept this key. Copy it again and check that nothing is missing."}
        try:
            good = reply and float(swarm.parse_json(
                reply["choices"][0]["message"]["content"])["total"]) == 76
        except (ValueError, KeyError, IndexError, TypeError):
            good = False
        if not good:
            why = ("busy or over its limit" if status in (429, 413) or status >= 500 else
                   "wrong answer to a simple test" if reply else "not available with this key")
            notes.append(f"{model}: {why}")
            continue
        makers.add(maker)
        name = model.split("/")[-1].replace(":free", "")
        while name in [a["name"] for a in agents]:
            name += f" ({provider})"
        agents.append({"name": name, "base_url": base, "key_env": key_env, "model": model,
                       "extra": True})
        added.append(name)
    if new_key:
        save_key(key_env, key)
    if added:
        save("agents.json", json.dumps(agents, indent=2))
    return {"added": added, "notes": notes}


def config():
    return json.loads(Path("agents.json").read_text(encoding="utf-8"))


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


def work(task, demo, mode, run):
    begin, agents = time.time(), []
    try:
        if demo:
            agents = [FakeAgent(n, run) for n in ("Asha", "Bolt", "Cleo", "Dev")]
        else:
            agents = [LiveAgent(c, run) for c in usable()]
        if len(agents) < 2:
            raise SystemExit("Switch on at least 2 agents under Models.")
        emit(type="agents", names=[a.name for a in agents])
        agents = [watch(a, demo) for a in agents]
        ranked = elect(gather(agents, task, mode, run), task, run)
        for leader in ranked:
            try:
                run.workers = [a for a in ranked if a is not leader] + run.late
                final = swarm.lead(leader, run.workers, task, run)
                break
            except swarm.AgentFailed as e:
                show(f"  ! leader {leader.name} failed ({e}); next in line takes over")
        else:
            raise SystemExit("Every agent was busy or failed. Wait a minute, then run it again.")
        (run.dir / "final.md").write_text(final, encoding="utf-8")
        builtins.print(f"Finished in {run.calls} calls. Saved in {run.dir}")
        emit(type="done", final=final, id=run.dir.name, calls=run.calls,
             seconds=round(time.time() - begin))
    except swarm.BudgetExceeded:
        emit(type="error", text="You stopped this run. The work so far is saved in its transcript."
             if Job.stopped else f"Stopped at the limit of {swarm.MAX_CALLS} calls. "
             "The work so far is saved in its transcript.")
    except (SystemExit, Exception) as e:
        emit(type="error", text=str(e) or repr(e))
    finally:
        run.over = True
        for a in agents:
            a.out = True  # stop any that are still trying
        with Job.lock:
            Job.running = False


def start(task, demo, mode):
    with Job.lock:
        if Job.running or finding.locked():
            return False
        run = LiveRun(swarm.MAX_CALLS)
        Job.number += 1
        Job.events = [{"type": "start", "task": task, "demo": demo}]
        Job.running, Job.run, Job.stopped = True, run, False
    (run.dir / "task.json").write_text(json.dumps({"task": task, "demo": demo, "mode": mode}), encoding="utf-8")
    builtins.print(f"\nRunning: {task[:100]}")
    threading.Thread(target=work, args=(task, demo, mode, run), daemon=True).start()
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
            return self.send(PAGE, kind="text/html")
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
                                  "running": Job.running, "calls": Job.run.calls if Job.run else 0,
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
            if not start(task, bool(data.get("demo")), mode):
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
                result = find_models(data["provider"], key)
                return self.send(result, 400 if "error" in result else 200)
            except (OSError, ValueError, KeyError) as e:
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
:root{--ink:#35206b;--soft:#6a5a92;--page:#fbf0f3;--table:#f3d9e1;--slip:#fff;--gold:#f6b81a;--green:#17694c;--line:#dcc3d0}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 "Avenir Next",Avenir,"Segoe UI",Ubuntu,sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:28px 28px 80px}
h1,h2,h3,.name{font-family:"Avenir Next Condensed","Avenir Next","Arial Narrow",Ubuntu,sans-serif}
header{display:flex;justify-content:space-between;align-items:baseline;gap:20px;flex-wrap:wrap}
h1{font-size:46px;line-height:1;margin:0;font-weight:800;letter-spacing:-.5px}
header p{margin:0;color:var(--soft)}
form{margin:22px 0 0;background:var(--slip);border:2px solid var(--ink)}
textarea{display:block;width:100%;min-height:84px;border:0;padding:16px 18px;font:inherit;font-size:18px;color:var(--ink);background:none;resize:vertical}
textarea::placeholder{color:#8b7daa}
.bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 12px;border-top:1px solid var(--line)}
.bar span{flex:1;min-width:180px;color:var(--soft);font-size:14px;padding-left:6px}
button{font:inherit;font-weight:600;color:var(--ink);background:none;border:2px solid var(--ink);padding:7px 16px;cursor:pointer}
button.main{background:var(--ink);color:#fff}
button.plain{border-color:transparent;text-decoration:underline;text-underline-offset:3px;padding:7px 8px}
button:hover:not(:disabled){background:var(--gold);color:var(--ink);border-color:var(--ink)}
button:disabled{opacity:.45;cursor:default}
:focus-visible{outline:3px solid var(--gold);outline-offset:2px}
[hidden]{display:none!important}
.bar label{display:flex;align-items:center;gap:6px;cursor:pointer}select,input[type=password]{font:inherit;font-size:15px;color:var(--ink);background:#fff;border:2px solid var(--ink);border-radius:0;padding:6px 8px;min-width:0}input[type=checkbox]{width:18px;height:18px;margin:0;accent-color:var(--ink)}
.models{margin-top:10px}.models summary{cursor:pointer;font-weight:600;padding:6px 0}
.models ul{list-style:none;margin:6px 0 16px;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:0 24px}
.models li{border-bottom:1px solid var(--line);padding:8px 0}.models label{display:flex;gap:10px;align-items:center;cursor:pointer}.models small{color:var(--soft);margin-left:auto;padding-left:8px}
.models form{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0;border:0;background:none}.models form input{flex:1;min-width:220px}.models p{margin:10px 0 0;color:var(--soft);max-width:80ch}.models a{color:var(--ink)}
.seat.out{opacity:.5;border-style:dotted}
.msg{margin:16px 0 0;padding:12px 16px;background:var(--gold)}
.steps{display:flex;list-style:none;margin:30px 0 14px;padding:0;gap:4px;flex-wrap:wrap}
.steps li{flex:1;min-width:76px;border-top:5px solid var(--line);padding-top:6px;color:var(--soft);font-size:15px}
.steps li.ok{border-color:var(--ink)}
.steps li.now{border-color:var(--gold);color:var(--ink);font-weight:700}
.live{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:28px}
.floor{position:relative;height:500px}
.floor::before{content:"";position:absolute;inset:12% 13%;background:var(--table);border-radius:50%}
.floor svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.floor path{fill:none;stroke:var(--ink);stroke-width:2;opacity:.75}
.floor path.job{stroke-dasharray:3 6;opacity:.45}
.floor path.on{stroke:var(--gold);stroke-width:4;opacity:1}
.seat{position:absolute;width:148px;min-height:78px;transform:translate(-50%,-50%);background:var(--slip);color:var(--ink);border:2px solid var(--ink);padding:9px 11px;text-align:left;font-weight:400;transition:left .8s ease,top .8s ease,background .4s}
.seat .name{display:block;font-weight:700;font-size:18px;line-height:1.12;overflow-wrap:anywhere;padding-right:14px}
.seat .what{display:block;font-size:13.5px;line-height:1.3;margin-top:3px;color:var(--soft)}
.seat.leader{background:var(--gold)}
.seat.leader .what{color:var(--ink)}
.seat.busy{border-style:dashed}
.seat.picked{outline:3px solid var(--ink);outline-offset:3px}
.seat.voted::after{content:"";position:absolute;right:9px;top:9px;width:7px;height:19px;border-radius:4px 4px 3px 3px;background:var(--ink)}
.seat.working::before{content:"";position:absolute;left:0;bottom:0;height:5px;width:35%;background:var(--ink);animation:go 1.3s ease-in-out infinite alternate}
@keyframes go{to{left:65%}}
.tally{display:flex;gap:4px;margin-top:6px;height:14px}
.tally i{width:3px;background:var(--ink);transform:rotate(8deg)}
.pts{display:block;font-weight:700;font-size:14px;margin-top:4px}
.key{margin:6px 0 0;color:var(--soft);font-size:14px}
.key b{display:inline-block;width:6px;height:15px;border-radius:4px 4px 3px 3px;background:var(--ink);vertical-align:-2px;margin-right:4px}
h2{font-size:27px;line-height:1.1;margin:0 0 10px;font-weight:700}
.feedhead{display:flex;justify-content:space-between;align-items:baseline;gap:10px}
.feed{height:492px;overflow:auto;border-top:2px solid var(--ink)}
.feed details,.feed p{margin:0;border-bottom:1px solid var(--line);padding:9px 2px}
.feed summary{cursor:pointer}
.feed p{color:var(--soft);font-size:14px}.feed p.won{background:var(--gold);color:var(--ink);font-size:16px;padding-left:10px}
.feed .md{font-size:15px;padding:4px 0 6px 16px}
.answer{margin-top:44px;background:var(--slip);border:2px solid var(--ink);padding:30px 36px 38px}
.answer .top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.answer .top h2{margin:0}
.md{overflow-wrap:anywhere}
.answer .md>p,.answer .md>ul,.answer .md>ol,.answer .md>blockquote{max-width:74ch}
.md h3{font-size:23px;line-height:1.2;margin:26px 0 8px}.md h4{font-size:18px;margin:20px 0 6px}
.md p{margin:0 0 12px;color:inherit;border:0;padding:0;font-size:inherit}
.md ul,.md ol{padding-left:24px;margin:0 0 12px}
.md pre{background:var(--page);padding:12px 14px;overflow:auto;font-size:14px}
.md code{background:var(--page);padding:1px 4px;font-size:.9em}.md pre code{padding:0}
.md blockquote{margin:0 0 12px;padding-left:14px;border-left:4px solid var(--gold)}
.md hr{border:0;border-top:1px solid var(--line);margin:22px 0}
.scroll{overflow-x:auto;margin:0 0 16px}
table{border-collapse:collapse;font-size:15px;min-width:100%}
th,td{text-align:left;vertical-align:top;padding:8px 14px 8px 0;border-bottom:1px solid var(--line);overflow-wrap:normal}
th{border-bottom:2px solid var(--ink)}
.past{margin-top:48px}
.past ul{list-style:none;margin:0;padding:0;border-top:2px solid var(--ink)}
.past li{display:flex;align-items:center;gap:14px;border-bottom:1px solid var(--line);padding:7px 0}
.past li div{flex:1;min-width:0}
.past li div>*{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.past small{color:var(--soft);font-size:14px}
@media(max-width:900px){.live{grid-template-columns:minmax(0,1fr)}.feed{height:auto;max-height:420px}}
@media(max-width:600px){.steps{flex-wrap:nowrap}.steps li{min-width:0;font-size:12px}.wrap{padding:20px 14px 60px}.floor{height:540px}.seat{width:112px;padding:7px 8px}.seat .name{font-size:15px}.answer{padding:20px 16px}.past li{flex-wrap:wrap}.past li div{flex-basis:100%}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}.seat.working::before{width:100%}}
</style>
</head>
<body>
<div class="wrap">
<header><h1>Swarm</h1><p>AI agents that elect their own leader. Built by Avani Singh.</p></header>
<form id="form">
<textarea id="task" aria-label="Task" placeholder="What should the agents work on? Say what you want, who it is for and any limits."></textarea>
<div class="bar"><span id="info"></span>
<label>Mode <select id="mode"><option value="auto">Auto: match the task</option><option value="fast">Fast: start with the first 3</option><option value="careful">Careful: wait up to 3 minutes for all</option></select></label>
<button type="button" class="plain" id="demo">Try with fake agents</button>
<button type="button" id="stop" hidden>Stop</button>
<button class="main" id="go">Run</button></div>
</form>
<details class="models" id="models"><summary>Models</summary>
<ul id="agents"></ul>
<form id="add"><select id="provider" aria-label="Provider"></select>
<input type="password" id="key" autocomplete="off" aria-label="API key">
<button id="find">Find models</button></form>
<p id="hint"></p><p id="found" role="status"></p></details>
<p class="msg" id="msg" role="alert" hidden></p>
<ol class="steps" id="steps"></ol>
<section class="live">
<div><div class="floor" id="floor"><svg id="lines" aria-hidden="true"></svg></div>
<p class="key"><b></b> has voted. Click an agent to see only what it said.</p></div>
<div><div class="feedhead"><h2 id="feedtitle">What happened</h2><button class="plain" id="all" hidden>Show everyone</button></div>
<div class="feed" id="feed" tabindex="0" aria-label="Events"></div></div>
</section>
<section class="answer" id="answer" hidden><div class="top"><h2>Final answer</h2><button id="copy">Copy</button></div><div class="md" id="final"></div></section>
<section class="past"><h2>Past runs</h2><ul id="runs"></ul></section>
</div>
<script>
const $=id=>document.getElementById(id), STEPS=["Pitch","Vote","Plan","Work","Review","Check","Answer"];
const STEP={pitch:0,vote:1,leader:1,plan:2,work:3,review:4,draft:5,critic:5};
const DOING={pitch:"writing its pitch",vote:"voting",plan:"making the plan",work:"working",review:"reviewing the work",final:"writing the draft",critic:"checking the draft","final revision":"writing the answer"};
let S,seen={job:0,n:0},playing=0,finalText="",online=true;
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

function reset(names=[]){
  S={names,seats:{},votes:{},leader:"",jobs:{},step:-1,only:"",done:false};
  names.forEach(n=>S.seats[n]={state:"",what:"ready",got:0,voted:false});
  $("floor").querySelectorAll(".seat").forEach(e=>e.remove());
  $("feed").replaceChildren();$("answer").hidden=true;$("msg").hidden=true;$("all").hidden=true;
  $("feedtitle").textContent="What happened";draw();
}
function seat(n){if(!S.seats[n]){S.names.push(n);S.seats[n]={state:"",what:"ready",got:0,voted:false}}return S.seats[n]}
function places(){
  const p={},round=S.names.filter(n=>n!=S.leader),small=$("floor").clientWidth<520;
  round.forEach((n,i)=>{const a=-Math.PI/2+i*2*Math.PI/round.length+(round.length==2?Math.PI/2:0);
    p[n]=[50+(small?35:38)*Math.cos(a),50+40*Math.sin(a)]});
  if(S.leader)p[S.leader]=[50,50];return p;
}
function draw(){
  const P=places(),box=$("floor");
  S.names.forEach(n=>{
    const s=S.seats[n];let e=[...box.querySelectorAll(".seat")].find(x=>x.dataset.n==n);
    if(!e){e=document.createElement("button");e.type="button";e.dataset.n=n;e.onclick=()=>filter(S.only==n?"":n);box.append(e)}
    e.className="seat "+s.state+(n==S.leader?" leader":"")+(s.voted?" voted":"")+(S.only==n?" picked":"");
    e.style.left=P[n][0]+"%";e.style.top=P[n][1]+"%";
    e.innerHTML=`<span class="name">${esc(n)}</span><span class="what">${esc(n==S.leader&&!s.state?"leader":s.what)}</span>`+(s.pts!=null?`<span class="pts">${s.pts} points</span>`:s.got?`<span class="tally" role="img" aria-label="${s.got} votes">${"<i></i>".repeat(s.got)}</span>`:"");
  });
  const W=box.clientWidth,H=box.clientHeight,xy=n=>[P[n][0]*W/100,P[n][1]*H/100];let d="";
  const line=(a,b,c)=>{const[x,y]=xy(a),[u,v]=xy(b),mx=(x+u)/2+(v-y)*.14,my=(y+v)/2-(u-x)*.14;d+=`<path class="${c}" d="M${x} ${y}Q${mx} ${my} ${u} ${v}"/>`};
  if(!S.leader)Object.entries(S.votes).forEach(([a,b])=>P[a]&&P[b]&&line(a,b,""));
  else S.names.forEach(n=>n!=S.leader&&Object.values(S.jobs).some(j=>j.worker==n)&&line(S.leader,n,S.seats[n].state=="working"?"on":"job"));
  $("lines").innerHTML=d;
  $("steps").innerHTML=STEPS.map((t,i)=>`<li class="${S.done||i<S.step?"ok":i==S.step?"now":""}"${!S.done&&i==S.step?' aria-current="step"':""}>${t}</li>`).join("");
}
function filter(n){
  S.only=n;$("all").hidden=!n;$("feedtitle").textContent=n?"What "+n+" said":"What happened";
  [...$("feed").children].forEach(e=>e.hidden=!!n&&e.dataset.who!=n);draw();
}
function add(who,title,body){
  const box=$("feed"),low=box.scrollHeight-box.scrollTop-box.clientHeight<60;
  const e=document.createElement(body?"details":"p");e.dataset.who=who;
  if(body)e.innerHTML=`<summary>${title}</summary><div class="md">${md(body)}</div>`;else e.innerHTML=title;
  e.hidden=!!S.only&&S.only!=who;box.append(e);if(low)box.scrollTop=box.scrollHeight;
}
function log({who,stage,text}){
  if(stage=="level")return add("","<strong>The agents</strong> "+esc(text));
  const s=seat(who),w="<strong>"+esc(who)+"</strong>",[kind,part]=stage.split(" ");
  S.step=kind in STEP?STEP[kind]:S.step;
  if(kind=="pitch"){s.what="has pitched";add(who,w+" made its pitch",text)}
  else if(kind=="vote"){
    const to=S.names.filter(n=>text.startsWith(n+" - "))[0]||text.split(" - ")[0];
    S.votes[who]=to;s.voted=true;s.what="liked "+to;if(S.seats[to])S.seats[to].got++;
    add(who,w+" liked <strong>"+esc(to)+"</strong> best",text.slice(to.length+3)||"No reason given.")}
  else if(kind=="leader"){S.leader=who;let pts=null;try{pts=JSON.parse(text.split("points: ")[1])}catch{}
    if(pts)for(const n in pts)if(S.seats[n])S.seats[n].pts=pts[n];
    S.names.forEach(n=>{if(S.seats[n].state!="out")S.seats[n].what="waiting"});add(who,w+` was elected leader with ${pts?pts[who]+" points":s.got+" vote"+(s.got==1?"":"s")}`);$("feed").lastChild.className="won"}
  else if(kind=="plan"){
    S.leader=who;S.jobs={};let list=[];try{list=JSON.parse(text)}catch{}
    list.forEach(j=>{S.jobs[j.id]=j;if(S.seats[j.worker])S.seats[j.worker].what="has part "+list.filter(x=>x.worker==j.worker).map(x=>x.id).join(", ")});
    add(who,w+` split the task into ${list.length} parts`,list.map(j=>`- **Part ${j.id}, ${j.worker}:** ${j.task}`).join("\n")||text)}
  else if(kind=="work"){s.what="finished part "+part;add(who,w+" finished part "+esc(part),text)}
  else if(kind=="review"){
    let r=null;try{r=JSON.parse(text)}catch{}
    if(r)add(who,w+" sent back part "+esc(Object.keys(r).join(", ")),Object.entries(r).map(([k,v])=>`**Part ${k}:** ${v}`).join("\n\n"));
    else add(who,w+(text=="all approved"?" approved all the work":" could not finish the review, so the critics will check it"))}
  else if(kind=="late"){s.state="";s.away=false;s.what="joined as a checker";add(who,w+" "+esc(text))}
  else if(kind=="draft")add(who,w+" has a draft ready",text);
  else if(kind=="critic"){s.what="checked the draft";add(who,w+" criticised the draft",text)}
}
function apply(e){
  if(e.type=="start"){reset();$("task").value=e.task}
  else if(e.type=="agents")reset(e.names);
  else if(e.type=="log")log(e);
  else if(e.type=="out"){const s=seat(e.who);s.state="out";s.away=true;s.what=e.what;add(e.who,"<strong>"+esc(e.who)+"</strong> "+esc(e.text))}
  else if(e.type=="status"){
    const s=seat(e.who);
    if(e.state=="idle"){s.state="";if(/^(writing|voting|making|working|reviewing|checking|busy)/.test(s.what))s.what="waiting"}
    else{s.state=e.state;s.what=e.state=="busy"?"busy, trying again in "+e.stage+"s":DOING[e.stage]||"working";
      const k={final:5,"final revision":6}[e.stage]??STEP[e.stage];if(e.state=="working"&&k>=0)S.step=k}}
  else if(e.type=="note"){const n=S.names.filter(n=>e.text.includes(n)).sort((a,b)=>b.length-a.length)[0]||"";add(n,esc(e.text))}
  else if(e.type=="done"){finish(e.final);runs();if(e.seconds!=null)$("info").dataset.t=`Finished in ${e.seconds>59?Math.floor(e.seconds/60)+" min ":""}${e.seconds%60} s with ${e.calls} calls`}
  else if(e.type=="error"){$("msg").textContent=e.text;$("msg").hidden=false;S.names.forEach(n=>S.seats[n].state="");runs()}
}
function finish(t){
  finalText=t;S.done=true;S.names.forEach(n=>Object.assign(S.seats[n],S.seats[n].away?{state:"out",what:"did not arrive"}:{state:"",what:"done"}));
  $("final").innerHTML=md(t);$("answer").hidden=false;$("copy").textContent="Copy";draw();
}
async function api(path,body){
  const r=await fetch(path,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{});
  const d=await r.json();if(!r.ok)throw Error(d.error);return d;
}
function fail(e){$("msg").textContent=e.message=="Failed to fetch"||e instanceof TypeError?"The swarm isn't running. Start it again in Terminal, then reload this page.":e.message;$("msg").hidden=false}
async function poll(){
  try{
    const d=await api(`/state?job=${seen.job}&since=${seen.n}`);
    if(!online){online=true;$("msg").hidden=true}
    if(d.running&&playing){playing=0}
    if(!playing){
      if(d.events.length){d.events.forEach(apply);draw()}
      seen={job:d.job,n:d.from+d.events.length};
      $("go").disabled=$("demo").disabled=d.running;$("stop").hidden=!d.running;if(!d.running)$("stop").disabled=false;
      if(d.running)$("info").textContent=$("stop").disabled?"Stopping when the current replies arrive":`${d.calls} of ${d.max} calls used`;
      else if($("info").dataset.t)$("info").textContent=$("info").dataset.t;
    }
  }catch(e){if(online){online=false;fail(e)}}
  setTimeout(poll,500);
}
async function run(demo){
  playing=0;const task=$("task").value.trim()||(demo?"Plan a hackathon for 100 students":"");$("msg").hidden=true;
  if(!task){fail(Error("Write a task first."));return $("task").focus()}
  try{await api("/run",{task,demo,mode:$("mode").value})}catch(e){fail(e)}
}
async function runs(){
  const list=await api("/runs").catch(()=>[]);
  $("runs").innerHTML=list.map(r=>{const m=r.id.match(/(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)/),d=new Date(m[1],m[2]-1,m[3],m[4],m[5]);
    return `<li><div><strong>${esc(r.title||"Untitled")}</strong><small>${d.toLocaleString([],{dateStyle:"medium",timeStyle:"short"})}${r.demo?", fake agents":""}</small></div><button data-id="${r.id}" class="plain">Open</button><button data-id="${r.id}" data-play="1">Replay</button></li>`}).join("")||"<li>Your finished runs will appear here.</li>";
}
async function open(id,replay){
  if(!$("stop").hidden)return fail(Error("Wait for this run to finish, or stop it first."));
  const me=playing=Date.now();
  let d;try{d=await api("/runs/"+id)}catch(e){return fail(e)}
  if(me!=playing)return;
  reset(d.names);if(d.task)$("task").value=d.task;
  if(!replay){d.events.forEach(apply);finish(d.final);return $("answer").scrollIntoView({behavior:"smooth"})}
  $("steps").scrollIntoView({behavior:"smooth"});
  $("msg").textContent="Replaying a past run. No calls are being used.";$("msg").hidden=false;
  for(const e of d.events){
    const k=e.stage.split(" ")[0];if(k=="level"){apply(e);continue}seat(e.who).state="working";S.seats[e.who].what=DOING[k=="draft"?"final":k]||"voting";S.step=STEP[k]??S.step;draw();
    await new Promise(r=>setTimeout(r,k=="work"||k=="draft"?1500:k=="leader"?600:1000));
    if(me!=playing)return;
    S.seats[e.who].state="";apply(e);draw();
  }
  finish(d.final);$("msg").textContent="Replay finished.";
}
$("form").onsubmit=e=>{e.preventDefault();run(false)};
$("demo").onclick=()=>run(true);
$("stop").onclick=()=>{$("stop").disabled=true;api("/stop",{task:""}).catch(fail)};
$("all").onclick=()=>filter("");
$("copy").onclick=()=>navigator.clipboard.writeText(finalText).then(()=>$("copy").textContent="Copied");
$("runs").onclick=e=>{const b=e.target.closest("button");if(b)open(b.dataset.id,b.dataset.play)};
$("task").onkeydown=e=>{if(e.key=="Enter"&&(e.metaKey||e.ctrlKey)&&!$("go").disabled)run(false)};
addEventListener("resize",()=>draw());
const LINKS={Google:"https://aistudio.google.com/apikey",Groq:"https://console.groq.com/keys",Mistral:"https://console.mistral.ai/api-keys",OpenRouter:"https://openrouter.ai/settings/keys",NVIDIA:"https://build.nvidia.com/settings/api-keys"};
const NOTE={Mistral:"Free plan, no card needed when last checked.",OpenRouter:"One key opens many free models, but only 50 free requests a day in total.",NVIDIA:"Free to try. Has open models from many companies."};
let T={agents:[],providers:[]};
async function team(first){
  T=await api("/team").catch(()=>T);const on=T.agents.filter(a=>a.on);
  $("info").dataset.t=T.error||(on.length>1?on.length+" agents ready":"Switch on at least 2 agents under Models");
  if($("go").disabled==false)$("info").textContent=$("info").dataset.t;
  $("models").querySelector("summary").textContent=`Models (${on.length} on)`;
  $("agents").innerHTML=T.agents.map(a=>`<li><label title="${esc(a.model)}"><input type="checkbox" data-n="${esc(a.name)}"${a.on?" checked":""}>${esc(a.name)}<small>${esc(a.from)}</small></label></li>`).join("");
  if(first)$("provider").innerHTML=[...T.providers].sort((a,b)=>a.key-b.key).map(p=>`<option>${p.name}</option>`).join("");
  if(!S.done&&S.step<0)reset(on.map(a=>a.name));hint();
}
function hint(){const p=$("provider").value,has=T.providers.find(x=>x.name==p)?.key;
  $("key").placeholder=has?"Key already saved. Leave empty to use it":"Paste your "+p+" key";
  $("hint").innerHTML=(has?"":`<a href="${LINKS[p]||"#"}" target="_blank" rel="noopener noreferrer">Get a ${p} key</a>. ${NOTE[p]||""} `)+"The key is saved only in the .env file on this computer."}
$("provider").onchange=()=>{$("found").textContent="";hint()};
$("agents").onchange=async e=>{try{await api("/models",{name:e.target.dataset.n,off:!e.target.checked})}catch(x){fail(x)}team()};
$("add").onsubmit=async e=>{e.preventDefault();const b=$("find");b.disabled=true;$("found").textContent="Testing models. This can take a few minutes.";
  try{const d=await api("/models",{provider:$("provider").value,key:$("key").value});$("key").value="";
    $("found").textContent=(d.added.length?"Added "+d.added.join(" and ")+".":"No new models passed the test.")+(d.notes.length?" Not added: "+d.notes.join("; ")+".":"")}
  catch(x){$("found").textContent=x instanceof TypeError?"The swarm isn't running. Start it again in Terminal.":x.message}
  b.disabled=false;team()};
(async()=>{reset();await team(true);runs();poll();
})();
</script>
</body>
</html>"""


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
    main()
