"""The web version's vote: each judge's scores become 10 points, so harsh and generous
judges count the same, and no one can score themselves."""
import json
import re
import unittest

from tests import helpers
import swarm_web


class Judge:
    """Gives every candidate the same score, except one favourite who gets more."""

    def __init__(self, name, base, favourite=None, bonus=0):
        self.name, self.base, self.favourite, self.bonus = name, base, favourite, bonus
        self.saw = []

    def ask(self, system, user):
        names = re.findall(r"^Candidate (\w+): plan by (\w+)$", user, re.M)
        self.saw.append({who for _, who in names})
        scores = {}
        for label, who in names:
            n = min(5, self.base + (self.bonus if who == self.favourite else 0))
            scores[label] = {k: n for k in swarm_web.CRITERIA}
        return json.dumps({"scores": scores, "reason": "best plan"})


class WebRun(helpers.QuietRun):
    """Logs like the live page does, so the test can read each ballot."""

    def log(self, who, stage, text):
        super().log(who, stage, text)
        swarm_web.emit(type="log", who=who, stage=stage, text=text)


def pitches(*agents):
    return [(a, f"plan by {a.name}", 3) for a in agents]


class WebVoteTest(unittest.TestCase):
    def setUp(self):
        self.run = WebRun()
        self.run.care = swarm_web.SIMPLE
        swarm_web.Job.events = []

    def test_every_judge_shares_out_exactly_10_points(self):
        harsh, generous = Judge("Harsh", base=1), Judge("Generous", base=5)
        swarm_web.elect(pitches(harsh, generous, Judge("X", 3), Judge("Y", 3)), "task", self.run)
        for ballot in self.ballots():
            self.assertAlmostEqual(sum(ballot.values()), 10, delta=0.2)

    def test_a_harsh_and_a_generous_judge_with_the_same_view_give_the_same_points(self):
        # Harsh scores its favourite 2 and the rest 1. Generous scores its favourite 4 and the
        # rest 2. Same opinion, different scale: on raw totals Generous would count double.
        harsh = Judge("Harsh", base=1, favourite="X", bonus=1)
        generous = Judge("Generous", base=2, favourite="X", bonus=2)
        swarm_web.elect(pitches(harsh, generous, Judge("X", 3), Judge("Y", 3)), "task", self.run)
        by_judge = dict(zip([e["who"] for e in self.vote_events()], self.ballots()))
        self.assertAlmostEqual(by_judge["Harsh"]["X"], by_judge["Generous"]["X"], delta=0.1)
        self.assertAlmostEqual(by_judge["Harsh"]["Y"], by_judge["Generous"]["Y"], delta=0.1)

    def test_the_favourite_of_most_judges_leads(self):
        judges = [Judge("A", 2, favourite="C", bonus=3), Judge("B", 2, favourite="C", bonus=3),
                  Judge("C", 3), Judge("D", 2, favourite="A", bonus=3)]
        ranked = swarm_web.elect(pitches(*judges), "task", self.run)
        self.assertEqual(ranked[0].name, "C")

    def test_nobody_scores_themselves(self):
        judges = [Judge(n, base=3) for n in ("A", "B", "C")]
        swarm_web.elect(pitches(*judges), "task", self.run)
        for j in judges:
            self.assertNotIn(j.name, j.saw[0])
            self.assertEqual(len(j.saw[0]), 2)

    def test_scores_outside_1_to_5_are_sent_back(self):
        class Wild(Judge):
            def __init__(self, name):
                super().__init__(name, base=3)
                self.calls = 0

            def ask(self, system, user):
                self.calls += 1
                reply = json.loads(super().ask(system, user))
                if self.calls == 1:
                    for row in reply["scores"].values():
                        row["fit"] = 9
                return json.dumps(reply)
        wild = Wild("W")
        swarm_web.elect(pitches(wild, Judge("A", 3), Judge("B", 3)), "task", self.run)
        self.assertEqual(wild.calls, 2)

    # ---- reading what the run logged ----
    def vote_events(self):
        return [e for e in swarm_web.Job.events if e.get("type") == "log" and e.get("stage") == "vote"]

    def ballots(self):
        out = []
        for text in (e["text"] for e in self.vote_events()):
            rows = re.findall(r"^\| (\w+) \|.*\| ([\d.]+) \|$", text, re.M)
            out.append({who: float(p) for who, p in rows})
        return out


class DifficultyTest(unittest.TestCase):
    def test_middle_picks_the_median(self):
        self.assertEqual(swarm_web.middle([5, 1, 3]), 3)
        self.assertEqual(swarm_web.middle([2, 4]), 4)


if __name__ == "__main__":
    unittest.main()
