"""
Pick a model for each agent and save it to agents.json.
Keep this next to swarm.py and run:  python3 pick_models.py
"""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from swarm import MAX_TOKENS, load_env

SHOW = 20
NOT_CHAT = re.compile(r"embed|whisper|tts|audio|speech|image|imagen|veo|dall|sora|video|realtime|"
                      r"moderation|guard|transcribe|live|aqa|instruct$|babbage|davinci|lyria|"
                      r"robotics|computer-use|codex|deep-research|orpheus|search", re.I)


def call(url, key, body=None):
    """Returns (reply, None) or (None, error message)."""
    req = urllib.request.Request(url, json.dumps(body).encode() if body else None, {
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "User-Agent": "mini-swarm/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r), None
    except urllib.error.HTTPError as e:
        text = " ".join(e.read().decode(errors="replace").split())
        return None, f"HTTP {e.code}: {text[:300]}"
    except (OSError, ValueError) as e:
        return None, repr(e)


def main():
    load_env()
    path = Path("agents.json")
    agents = json.loads(path.read_text(encoding="utf-8"))
    ready = 0
    for a in agents:
        key = os.environ.get(a["key_env"], "")
        if not key:
            print(f"\n{a['name']}: no key set, skipping")
            continue
        base = a["base_url"].rstrip("/")
        reply, error = call(base + "/models", key)
        if error:
            print(f"\n{a['name']}: could not list models. {error}")
            continue
        models = sorted(reply.get("data") or [], key=lambda m: -(m.get("created") or 0))
        ids = [re.sub(r"^models/", "", m["id"]) for m in models]
        ids = [i for i in ids if not NOT_CHAT.search(i)]
        print(f"\n=== {a['name']} (now: {a['model']}) ===")
        for n, i in enumerate(ids[:SHOW], 1):
            print(f"{n:3}. {i}")
        if len(ids) > SHOW:
            print(f"     ...and {len(ids) - SHOW} more. You can type any model ID.")

        while True:
            pick = input("Number or model ID (Enter to skip): ").strip()
            if not pick:
                break
            if pick.isdigit():
                if not 1 <= int(pick) <= min(SHOW, len(ids)):
                    print("  That number is not in the list.")
                    continue
                pick = ids[int(pick) - 1]
            print(f"  testing {pick} ...")
            _, error = call(base + "/chat/completions", key, {
                "model": pick, a.get("token_param", "max_tokens"): MAX_TOKENS,
                "messages": [{"role": "user", "content": "Reply with just: OK"}]})
            if error:
                print(f"  did not work, try another. {error}")
                continue
            a["model"] = pick
            path.write_text(json.dumps(agents, indent=2) + "\n", encoding="utf-8")
            ready += 1
            print("  works, saved")
            break
    print(f"\n{ready} agent(s) tested and ready.", end=" ")
    print('Now run: python3 swarm.py "your real task"' if ready >= 2
          else "You need at least 2.")


if __name__ == "__main__":
    main()
