"""
Does the team beat one model on its own? Runs every task in eval/tasks.py twice: once
through the full swarm (pitch, vote, plan, work, review, check) and once through a single
model with the same calculator. Both must end with a FINAL ANSWER line, which is scored
against the right number.

    python3 eval/compare.py --demo              check the plumbing, no keys, no cost
    python3 eval/compare.py                     real run with agents.json and .env
    python3 eval/compare.py --single Groq       choose which model runs alone
    python3 eval/compare.py --only emi,tank     run some tasks only

Writes eval/results.md and eval/results.json. A real run uses about 20 to 40 API calls a
task for the team and 1 or 2 for the single model, so free plans may need a few sittings:
use --only to split it up, and results for tasks already done are kept.
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import swarm  # noqa: E402
from calculator import calc_ask  # noqa: E402
from eval.tasks import TASKS  # noqa: E402

OUT = Path(__file__).resolve().parent
ASK_FOR_ANSWER = ("\n\nShow your working, then end with one line in exactly this form: "
                  "FINAL ANSWER: <number only, no units or commas>")
NUMBER = re.compile(r"-?\d[\d,]*\.?\d*")


def read_answer(text):
    """The number on the FINAL ANSWER line, or the last number in the text if there is none."""
    line = re.findall(r"FINAL ANSWER[\s:*=]*(.*)", text, re.I)  # keep a leading minus sign
    found = NUMBER.findall(line[-1] if line else text)
    if not found:
        return None
    try:
        return float(found[0 if line else -1].replace(",", ""))
    except ValueError:
        return None


def is_right(got, want):
    return got is not None and abs(got - want) <= max(0.01 * abs(want), 0.5)


class DemoSolo(swarm.DemoAgent):
    """A pretend single model for --demo: right on even tasks, wrong on odd ones."""
    turn = 0

    def ask(self, system, user):
        self.run.count_call()
        DemoSolo.turn += 1
        task = next(t for t in TASKS if t["q"] in user)
        guess = task["answer"] if DemoSolo.turn % 2 else task["answer"] * 1.5
        return f"Working...\nFINAL ANSWER: {guess:.2f}"


def team_answer(agents, task, run):
    ranked = swarm.elect(agents, task, run)
    for leader in ranked:
        try:
            return swarm.lead(leader, [a for a in ranked if a is not leader], task, run)
        except swarm.AgentFailed as e:
            print(f"  ! leader {leader.name} failed ({e}); next in line takes over")
    raise swarm.AgentFailed("every leader failed")


def solo_answer(agent, task):
    return calc_ask(agent, "You are a careful assistant. Answer the task.", task)


def attempt(fn, run):
    """Run one side of one task. Returns (answer text, API calls, seconds, error)."""
    before, start = run.calls, time.time()
    try:
        text, error = fn(), ""
    except (swarm.AgentFailed, swarm.BudgetExceeded, SystemExit) as e:
        text, error = "", str(e) or type(e).__name__
    return text, run.calls - before, round(time.time() - start, 1), error


def load_agents(run, demo):
    if demo:
        team = [swarm.DemoAgent(n, run) for n in ("Asha", "Bolt", "Cleo", "Dev")]
        return team, DemoSolo("Solo", run)
    swarm.load_env(ROOT / ".env")
    team = []
    for cfg in json.loads((ROOT / "agents.json").read_text(encoding="utf-8")):
        try:
            team.append(swarm.Agent(cfg, run))
        except swarm.AgentFailed as e:
            print(f"  ! skipping {cfg['name']}: {e}")
    if len(team) < 2:
        raise SystemExit("Need at least 2 agents with keys set in .env.")
    return team, None


def write_report(rows, solo_name, demo):
    name = "demo-results" if demo else "results"
    (OUT / f"{name}.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    done = [r for r in rows if not r["team"]["error"] and not r["solo"]["error"]]
    team_right = sum(r["team"]["right"] for r in done)
    solo_right = sum(r["solo"]["right"] for r in done)
    lines = [
        "# Team vs single model" + (" (demo run: pretend agents, not a real result)" if demo else ""),
        "",
        f"Tasks scored: {len(done)} of {len(rows)} (the rest hit an API error on one side).",
        "",
        "| | Team | Single model |",
        "|---|---|---|",
        f"| Right answers | {team_right} of {len(done)} | {solo_right} of {len(done)} |",
        f"| API calls per task | {avg(done, 'team', 'calls')} | {avg(done, 'solo', 'calls')} |",
        f"| Seconds per task | {avg(done, 'team', 'seconds')} | {avg(done, 'solo', 'seconds')} |",
        "",
        f"Single model: {solo_name}. A task counts as right when the FINAL ANSWER is within 1% "
        "(or 0.5) of the true value.",
        "",
        "| Task | Right answer | Team | Single |",
        "|---|---|---|---|",
    ]
    for r in rows:
        lines.append(f"| {r['id']} | {r['answer']:,.2f} | {cell(r['team'])} | {cell(r['solo'])} |")
    (OUT / f"{name}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nTeam {team_right}/{len(done)}, single {solo_right}/{len(done)}. "
          f"Saved eval/{name}.md")


def avg(rows, side, key):
    return round(sum(r[side][key] for r in rows) / len(rows), 1) if rows else "-"


def cell(side):
    if side["error"]:
        return "error"
    got = "none" if side["got"] is None else f"{side['got']:,.2f}"
    return ("✅ " if side["right"] else "❌ ") + got


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--demo", action="store_true", help="pretend agents, no keys, no cost")
    p.add_argument("--single", help="name from agents.json to run alone (default: the first)")
    p.add_argument("--only", help="comma-separated task ids")
    p.add_argument("--max-calls", type=int, default=swarm.MAX_CALLS)
    args = p.parse_args()

    tasks = [t for t in TASKS if not args.only or t["id"] in args.only.split(",")]
    saved = OUT / "results.json"
    rows = {r["id"]: r for r in json.loads(saved.read_text())} if saved.exists() and not args.demo else {}

    for n, t in enumerate(tasks, 1):
        print(f"\n===== {n}/{len(tasks)}: {t['id']} =====")
        run = swarm.Run(args.max_calls)
        team, solo = load_agents(run, args.demo)
        if solo is None:
            solo = next((a for a in team if a.name == args.single), team[0]) if args.single else team[0]
        question = t["q"] + ASK_FOR_ANSWER
        sides = {}
        for side, fn in (("team", lambda: team_answer(team, question, run)),
                         ("solo", lambda: solo_answer(solo, question))):
            text, calls, seconds, error = attempt(fn, run)
            got = read_answer(text)
            sides[side] = {"got": got, "right": is_right(got, t["answer"]), "calls": calls,
                           "seconds": seconds, "error": error}
            (run.dir / f"{side}.md").write_text(text or error, encoding="utf-8")
        rows[t["id"]] = {"id": t["id"], "answer": t["answer"], "single_model": solo.name, **sides}
        write_report([rows[k] for k in [x["id"] for x in TASKS] if k in rows],
                     solo.name, args.demo)


if __name__ == "__main__":
    main()
