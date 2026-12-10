#!/usr/bin/env python3
"""UserPromptSubmit hook: in Orca, name a standalone PR review chat "PR Review #<n>".

The review skill later extends the name with the subject. Never blocks the prompt.
Run `python3 -I pr-review-tab.py test` for the self-check.
"""
import json
import os
import re
import subprocess
import sys

# Worker briefs are long; a user's review request is short. Skip long prompts so workers keep their names.
MAX_LEN = 600
SKILL = re.compile(r"^\s*[/$](?:[\w-]+:)?(?:fe|be)-review\b(.*)", re.DOTALL | re.IGNORECASE)
PR_URL = re.compile(r"github\.com/[\w.-]+/[\w.-]+/pull/(\d+)")
HASH = re.compile(r"#(\d+)\b")
PR_WORD = re.compile(r"\bPR\s*#?\s*(\d+)\b", re.IGNORECASE)
BARE = re.compile(r"^\s*(\d+)\b")


def pr_number(prompt):
    """Return the PR number of a standalone review request, or None."""
    if len(prompt) > MAX_LEN:
        return None
    skill = SKILL.match(prompt)
    if not skill and not re.search(r"\breview", prompt, re.IGNORECASE):
        return None
    for pat in (PR_URL, PR_WORD, HASH):
        m = pat.search(prompt)
        if m:
            return m.group(1)
    m = skill and BARE.match(skill.group(1))
    return m.group(1) if m else None


def main():
    if not os.environ.get("ORCA_AGENT_SESSION_ID"):
        return
    try:
        n = pr_number(json.load(sys.stdin).get("prompt", ""))
        if n:
            subprocess.run(["orca", "chat", "rename", "--name", f"PR Review #{n}"],
                           check=False, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError, ValueError):
        return  # A naming failure must never block the prompt.


def test():
    cases = {
        "/be-review 123": "123",
        "/fe-review https://github.com/o/r/pull/4521": "4521",
        "$fe-review web#88": "88",
        "/be-review": None,
        "review PR 77 please": "77",
        "review https://github.com/o/r/pull/9": "9",
        "re-review #301": "301",
        "fix bug #12": None,
        "review this file": None,
        "review PR 5 " + "x" * MAX_LEN: None,
    }
    for prompt, want in cases.items():
        got = pr_number(prompt)
        assert got == want, f"{prompt[:40]!r}: got {got}, want {want}"
    print(f"pr-review-tab: {len(cases)} cases ok")


if __name__ == "__main__":
    test() if sys.argv[1:] == ["test"] else main()
