"""Small fakes shared by the tests. Nothing here calls a real API."""
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import swarm  # noqa: E402


class QuietRun(swarm.Run):
    """A run that writes its transcript to a temporary folder."""

    def __init__(self, max_calls=100):
        self.max_calls, self.calls = max_calls, 0
        self.lock = swarm.threading.Lock()
        self.dir = Path(tempfile.mkdtemp(prefix="swarm-test-"))

    def log(self, who, stage, text):
        with self.lock, (self.dir / "transcript.md").open("a", encoding="utf-8") as f:
            f.write(f"## {stage}: {who}\n\n{text}\n\n")


class Scripted:
    """Gives back replies from a list, in order, and remembers what it was asked."""

    def __init__(self, replies, name="Scripted"):
        self.name, self.replies, self.prompts = name, list(replies), []

    def ask(self, system, user):
        self.prompts.append((system, user))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Broken:
    """An agent whose API is always down."""

    def __init__(self, name):
        self.name, self.calls = name, 0

    def ask(self, system, user):
        self.calls += 1
        raise swarm.AgentFailed(f"{self.name}: HTTP 503")


class Voter:
    """Votes for one fixed agent by name, whatever label it was given."""

    def __init__(self, name, favourite, pitch="My plan."):
        self.name, self.favourite, self.pitch = name, favourite, pitch
        self.saw = []

    def ask(self, system, user):
        if "STAGE: PITCH" in system:
            return f"{self.pitch} ({self.name})"
        labels = dict(re.findall(r"^Candidate (\w+): .*\((\w+)\)$", user, re.M))
        self.saw.append(set(labels.values()))
        pick = next((label for label, who in labels.items() if who == self.favourite),
                    next(iter(labels)))
        return json.dumps({"vote": pick, "reason": "best plan"})
