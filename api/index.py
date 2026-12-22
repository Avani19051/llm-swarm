"""Entry point for the hosted site on Vercel. Everything lives in swarm_web.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from swarm_web import hosted  # noqa: E402


def app(environ, start_response):
    return hosted(environ, start_response)
