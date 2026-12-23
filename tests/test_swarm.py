"""The core flow in swarm.py: JSON parsing, the budget, the vote, planning and failover."""
import json
import unittest

from tests import helpers
import swarm


class ParseJsonTest(unittest.TestCase):
    def test_finds_json_inside_prose_and_code_fences(self):
        reply = 'Sure! Here it is:\n```json\n{"vote": "C2", "reason": "clear"}\n```\nThanks.'
        self.assertEqual(swarm.parse_json(reply), {"vote": "C2", "reason": "clear"})

    def test_skips_broken_braces_before_the_real_object(self):
        self.assertEqual(swarm.parse_json('{oops} then {"a": 1}'), {"a": 1})

    def test_no_json_raises(self):
        with self.assertRaises(ValueError):
            swarm.parse_json("I refuse to answer in JSON.")


class AskJsonTest(unittest.TestCase):
    def test_retries_once_and_says_what_was_wrong(self):
        agent = helpers.Scripted(['{"vote": "C9"}', '{"vote": "C1"}'])

        def check(d):
            if d["vote"] != "C1":
                raise ValueError("vote must be C1")
            return d
        self.assertEqual(swarm.ask_json(agent, "SYS", "task", check), {"vote": "C1"})
        self.assertIn("vote must be C1", agent.prompts[1][1])

    def test_gives_up_after_two_bad_replies(self):
        agent = helpers.Scripted(["nope", "still nope"])
        with self.assertRaises(swarm.AgentFailed):
            swarm.ask_json(agent, "SYS", "task", lambda d: d)


class BudgetTest(unittest.TestCase):
    def test_stops_at_the_call_limit(self):
        run = helpers.QuietRun(max_calls=3)
        for _ in range(3):
            run.count_call()
        with self.assertRaises(swarm.BudgetExceeded):
            run.count_call()

    def test_a_demo_run_stays_under_the_limit(self):
        run = helpers.QuietRun(max_calls=100)
        agents = [swarm.DemoAgent(n, run) for n in ("Asha", "Bolt", "Cleo", "Dev")]
        ranked = swarm.elect(agents, "Plan a hackathon", run)
        final = swarm.lead(ranked[0], ranked[1:], "Plan a hackathon", run)
        self.assertTrue(final)
        self.assertLessEqual(run.calls, 100)


class ElectTest(unittest.TestCase):
    def test_nobody_sees_or_votes_for_their_own_pitch(self):
        run = helpers.QuietRun()
        agents = [helpers.Voter("A", "C"), helpers.Voter("B", "C"),
                  helpers.Voter("C", "A"), helpers.Voter("D", "C")]
        ranked = swarm.elect(agents, "task", run)
        self.assertEqual(ranked[0].name, "C")
        for a in agents:
            for seen in a.saw:
                self.assertNotIn(a.name, seen)
                self.assertEqual(len(seen), len(agents) - 1)

    def test_agents_that_fail_to_pitch_are_left_out(self):
        run = helpers.QuietRun()
        agents = [helpers.Voter("A", "B"), helpers.Voter("B", "A"), helpers.Broken("X")]
        ranked = swarm.elect(agents, "task", run)
        self.assertEqual({a.name for a in ranked}, {"A", "B"})

    def test_needs_two_working_agents(self):
        run = helpers.QuietRun()
        with self.assertRaises(SystemExit):
            swarm.elect([helpers.Voter("A", "A"), helpers.Broken("X")], "task", run)


class PlanTest(unittest.TestCase):
    def plan(self, subtasks):
        leader = helpers.Scripted([json.dumps({"subtasks": subtasks})] * 2, name="Lead")
        workers = [helpers.Scripted([], name="W1"), helpers.Scripted([], name="W2")]
        return swarm.make_plan(leader, workers, "task")

    def test_accepts_a_valid_plan(self):
        subs = self.plan([{"id": 1, "worker": "W1", "task": "Research", "depends_on": []},
                          {"id": 2, "worker": "W2", "task": "Draft", "depends_on": [1]}])
        self.assertEqual([s["id"] for s in subs], ["1", "2"])
        self.assertEqual(subs[1]["depends_on"], ["1"])

    def test_rejects_unknown_workers(self):
        with self.assertRaises(swarm.AgentFailed):
            self.plan([{"id": 1, "worker": "Nobody", "task": "a", "depends_on": []},
                       {"id": 2, "worker": "W1", "task": "b", "depends_on": []}])

    def test_rejects_depending_on_a_later_subtask(self):
        with self.assertRaises(swarm.AgentFailed):
            self.plan([{"id": 1, "worker": "W1", "task": "a", "depends_on": [2]},
                       {"id": 2, "worker": "W2", "task": "b", "depends_on": []}])

    def test_rejects_a_single_subtask(self):
        with self.assertRaises(swarm.AgentFailed):
            self.plan([{"id": 1, "worker": "W1", "task": "a", "depends_on": []}])


class FailoverTest(unittest.TestCase):
    def test_another_worker_takes_over_a_failed_subtask(self):
        run = helpers.QuietRun()
        sub = {"id": "1", "worker": "Down", "task": "Write it", "depends_on": []}
        backup = helpers.Scripted(["done by backup"], name="Backup")
        out = swarm.do_subtask(sub, [helpers.Broken("Down"), backup], "task", {}, run)
        self.assertEqual(out, "done by backup")

    def test_subtasks_run_in_dependency_order(self):
        run = helpers.QuietRun()
        plan = [{"id": "1", "worker": "W", "task": "first", "depends_on": []},
                {"id": "2", "worker": "W", "task": "second", "depends_on": ["1"]}]
        worker = helpers.Scripted(["result one", "result two"], name="W")
        results = swarm.execute(plan, [worker], "task", run)
        self.assertEqual(results, {"1": "result one", "2": "result two"})
        self.assertIn("RESULT OF SUBTASK 1:\nresult one", worker.prompts[1][1])


if __name__ == "__main__":
    unittest.main()
