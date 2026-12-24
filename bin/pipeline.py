#!/usr/bin/env python3
"""The ticket pipeline as code: what runs next, its brief, and the one command that starts it.

  python3 -I pipeline.py init --ticket T --base REF --repo PATH [--repo PATH …] [--related PATH …] [--small]
  python3 -I pipeline.py next --ticket T [--final]
  python3 -I pipeline.py set  --ticket T [--builder <worker id> --repo PATH] [--slices s1,s2,…] [--task <id>]
  python3 -I pipeline.py advance-slice --ticket T --repo PATH
  python3 -I pipeline.py record-review --ticket T --repo PATH --round N --verdict FILE [--triage FILE]
  python3 -I pipeline.py status [--ticket T]
  python3 -I pipeline.py check-models

status prints JSON for the Ticket Board panel: every /tmp ticket's verdict, phase and review rounds.
It makes next's decision but writes nothing. check-models checks every role in roles.toml against
Orca's `orca agent models` catalog; next checks the role it is about to launch when the host is Orca.

init writes /tmp/<ticket>/pipeline.json. The orchestrator saves the ticket text as /tmp/<ticket>/ticket.md:
next prints STOP until it exists, and every brief points to it. A --small ticket also STOPs before its
first build until the orchestrator writes design.md. Any ticket STOPs before its first build while
design.md, map.md, spec.md or plan-review.md has (or once had: pipeline.json keeps it) an 'Ask <n>' line that decisions.md doesn't answer
with '- Ask <n>: <answer>. Approved by user <date>'. next reads the scratch folder (map.md, spec.md, plan-review.md,
decisions.md, ledgers, outcomes.csv, checks receipts, saved rounds), prints the phase and why,
writes that phase's brief to /tmp/<ticket>/briefs/ and prints the host command to run. A phase
that needs the orchestrator or the user (plan review, NEEDS_DECISION, a recurring finding) prints
STOP and what to do instead. Exit 0 = a command to run, 2 = STOP, 3 = done (CLEAN everywhere).

record-review --triage takes the orchestrator's decision on each required finding, as a JSON list:
  [{"id": "F3", "action": "keep|downgrade|drop", "severity": "Should-fix|Minor|Nit", "evidence": "path:line", "reason": "..."}]
The reviewer's verdict stays as written. The ledger, the status and outcomes.csv use the triaged severities.

The agent, model and effort come from roles.toml (plus roles.local.toml). The command lines come from
adapters/<host>/host.toml: Orca by default, or the host that `[host] name` in roles.local.toml picks.
Keys in that `[host]` table override the manifest's.

Each repo gets its own builder, started in that repo's workspace (Orca: `--worktree path:<checkout>`).
Repos go one at a time in --repo order: build, review rounds, CLEAN, then the next repo's builder.
List the repo whose contract the others consume first (backend before frontend).

shortcut: prints commands instead of running them, because host --json ids are not a
stable contract here; the orchestrator runs the line and records the builder with `set`.
"""
import argparse
import fcntl
import json
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ticket as T
from checks import load_toml

RECEIPTS = Path("/tmp").resolve() / "agent-review-receipts"  # review-gate.py writes these
OVERRIDES = Path.home() / "agent-workflow" / "gate-overrides.log"  # review-gate.py logs each approved skip here

ROLES = load_toml(HERE / "roles.toml")
def load_host(local):
    """adapters/<name>/host.toml (default orca) with roles.toml's [host] keys on top."""
    path = HERE.parent / "adapters" / local.get("name", "orca") / "host.toml"
    if not path.exists():
        sys.exit(f"pipeline.py: no host manifest at {path}; fix [host] name in roles.local.toml")
    host = tomllib.loads(path.read_text())
    return {**host, **local, "providers": {**host.get("providers", {}), **local.get("providers", {})}}


HOST = load_host(ROLES.get("host") or {})


def role_spec(name, roles=ROLES):
    """The role table from roles.toml (planner falls back to investigator when omitted)."""
    return roles.get(name) or (roles["investigator"] if name == "planner" and "investigator" in roles else roles[name])


def role(name, host=HOST):
    """The host's agent, model and effort flags for a role in roles.toml."""
    r = role_spec(name)
    # effort is optional: some agents take no effort flag.
    effort = host["effort"].format(effort=r["effort"]) if r.get("effort") else ""
    return host["agent"].format(agent=r["agent"], provider=host["providers"].get(r["agent"], r["agent"]),
                                model=r["model"], effort=effort)


ORCA_MODELS_TIMEOUT = 15
_ORCA_SKIP = re.compile(
    r"unknown command|unknown option|incompatible_runtime|method_not_found|not running|econnrefused|daemon", re.IGNORECASE)


def is_orca_host(host=HOST):
    """True when the host launches workers through the local Orca CLI (false for eval worker.py and other hosts)."""
    return host.get("name") == "orca" and host.get("start", "").lstrip().startswith("orca ")


def orca_models(agent, runner=None):
    """Query `orca agent models --agent <agent> --json`. Returns ('ok', {id: efforts|None}) or ('skip'|'fail', reason)."""
    cmd = ["orca", "agent", "models", "--agent", agent, "--json"]
    try:
        p = runner(cmd) if runner else subprocess.run(
            cmd, check=False, capture_output=True, text=True, timeout=ORCA_MODELS_TIMEOUT)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as e:
        return "skip", str(e)
    try:
        data = json.loads(p.stdout)
    except ValueError:
        msg = (p.stderr or p.stdout or f"exit {p.returncode}").strip().splitlines()
        return "skip", msg[-1] if msg else f"exit {p.returncode}"
    if not isinstance(data, dict):
        return "skip", "unexpected JSON from orca agent models"
    if data.get("ok") is False:
        err = data.get("error") or {}
        code, msg = str(err.get("code") or ""), str(err.get("message") or "").strip()
        if _ORCA_SKIP.search(f"{code} {msg}"):
            return "skip", msg or code
        return "fail", msg or code or f"unknown agent {agent}"
    res = data.get("result") or {}
    rows = res.get("models")
    if not isinstance(rows, list) or not rows:
        note = " (listing in progress)" if res.get("listingInProgress") else ""
        return "skip", f"no models listed for {agent}{note}"
    catalog = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        effs = None
        if row.get("effortsKnown") is not False and isinstance(row.get("efforts"), list):
            effs = [str(e["value"]) for e in row["efforts"] if isinstance(e, dict) and e.get("value")]
        catalog[str(row["id"])] = effs
    if not catalog:
        return "skip", f"no usable models listed for {agent}"
    return "ok", catalog


def check_role_model(name, roles=ROLES, host=HOST, cache=None, runner=None, check_all_efforts=False):
    """Verify one role's model and effort against Orca's catalog. Returns ('ok'|'fail'|'skip', detail)."""
    r = role_spec(name, roles)
    agent, model = r["agent"], r["model"]
    if cache is not None and agent in cache:
        st, catalog = cache[agent]
    else:
        st, catalog = orca_models(agent, runner=runner)
        if cache is not None:
            cache[agent] = (st, catalog)
    if st != "ok":
        return st, f"{name} ({agent}): {catalog}"
    if model not in catalog:
        avail = ", ".join(sorted(catalog))
        return "fail", f"{name}: {agent} model {model!r} is not in Orca's catalog (available: {avail})"
    want = [r["effort"]] if r.get("effort") else []
    if check_all_efforts:
        want.extend(e for e in (r.get("efforts") or []) if e not in want)
    allowed = catalog[model]
    if want and allowed:
        bad = [e for e in want if e not in allowed]
        if bad:
            return "fail", (f"{name}: {agent} model {model!r} rejects effort {', '.join(bad)} "
                            f"(available: {', '.join(allowed)})")
    eff = f" ({r['effort']})" if r.get("effort") else ""
    return "ok", f"{name}: {agent} {model}{eff}"


def check_models(roles=ROLES, host=HOST, runner=None):
    """Check every configured role in roles.toml against Orca's model catalog."""
    if not is_orca_host(host):
        print("check-models: skipped (host start command is not Orca)")
        return 0
    cache, failed = {}, False
    for name, spec in roles.items():
        if not (isinstance(spec, dict) and spec.get("agent") and spec.get("model")):
            continue
        st, msg = check_role_model(name, roles=roles, host=host, cache=cache, runner=runner, check_all_efforts=True)
        print(f"{st.upper():4s} {msg}")
        failed |= st != "ok"
    return 1 if failed else 0


# The design check and the planner both list how a new step combines with existing steps on the same input.
COMBINE = "For each existing step that works on the same input as a new step (such as an existing strip or normalisation), say whether the ticket settles how they combine: which runs first, and whether both apply. For each one it settles, quote the ticket sentence. A quote settles it only when it names that step or its output: a general word such as 'normalisation' does not say whether a strip is part of it. When no quote settles it, write '- Ask <n>: <question>' with options and a recommendation. "
PLAYBOOK = "~/agent-workflow/ticket-workflow.md"
READ_ALL = f"Read {PLAYBOOK} first and follow your role in it."
# Builders and planners read only their sections: the rest of the playbook is the orchestrator's.
READ = {"builder": f"Read only these sections of {PLAYBOOK}: Roles, After implementing, Repairing findings. The rest is the orchestrator's.",
        "investigator": f"Read only these sections of {PLAYBOOK}: Roles, Scratch files. The rest is the orchestrator's.",
        "planner": f"Read only these sections of {PLAYBOOK}: Roles, Scratch files, Before coding. The rest is the orchestrator's."}
ROUND_STATUS = {"CLEAN", "FINDINGS", "NEEDS_DECISION", "DELTA_PASS", "INCOMPLETE"}
REQUIRED = ("blocking", "should-fix")
LATE_ROUND = 4  # from this round on, a new finding in code no repair touched is required only when Blocking
# A repair this big, or one that touches a file an earlier repair changed, gets a delta review first.
DELTA_LINES, DELTA_FILES = 50, 3
DOCS_SWEEP = ("Before each review, list each behavior the change adds, changes or removes. Search docs, runbooks, "
              "docstrings, comments and test names for each one, and fix every stale description in one pass. ")
CLIENT_RULES = ("Read the client add-on (~/agent-workflow/clients/<origin owner>/review.md) and the standards and rubric "
                "it names: the reviewer judges your code by them.")


def load(folder):
    f = folder / "pipeline.json"
    if not f.exists():
        sys.exit(f"no {f}; run pipeline.py init first")
    return json.loads(f.read_text())


def decisions(folder):
    d = folder / "decisions.md"
    return sorted(set(re.findall(r"^\s*(?:#+\s*|- \*\*|\*\*)?(D\d+)\b", d.read_text(), re.MULTILINE)),
                  key=lambda x: int(x[1:])) if d.exists() else []


def brief(folder, name, lines):
    p = folder / "briefs" / f"{name}.md"
    p.parent.mkdir(exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    return p


def builders(s):
    """{checkout: dispatch}; a single-builder state from before per-repo builders covers every repo."""
    b = dict(s.get("builders") or {})
    return b or ({r: s["builder"] for r in s["repos"]} if s.get("builder") else {})


def start(p, title, agent, s, deps=True, checkout=None, host=HOST):
    """The host's start line; checkout=None starts the worker in the orchestrator's workspace."""
    dep = host["deps"].format(task=s["last_task"]) if deps and s.get("last_task") else ""
    where = host["where_repo"].format(checkout=checkout) if checkout else host["where_shared"]
    return host["start"].format(agent=agent, where=where, title=title, dep=dep, brief=p)


def head(s, ticket, folder):
    return [f"Ticket: {ticket}", *[f"Checkout: {r}" for r in s["repos"]], *[f"Related: {r}" for r in s["related"]],
            f"Base: {s['base']}", f"Scratch: {folder}", f"Ticket text: {folder}/ticket.md (the requirements; read it first)",
            *([f"Design check: {folder}/design.md"] if (folder / "design.md").exists() else []),
            f"Decisions in force: {', '.join(decisions(folder)) or 'none yet'}",
            READ_ALL,
            "Never sleep or poll for a worker. After you start one, end your turn and let the host deliver the result.", ""]


def reading(lines, who):
    return [READ[who] if line == READ_ALL else line for line in lines]


def diff_files(text):
    return set(re.findall(r"^diff --git a/(\S+)", text, re.MULTILINE))


def needs_delta(folder, name, rnd):
    """Why the repair saved as round rnd needs a delta review before the full one, or None to go straight to full.

    shortcut: size and file overlap only. A repair that narrows input or changes a parser can't be seen here,
    and such a repair goes to the full review."""
    diff = folder / f"{name}-round-{rnd}.diff"
    if not diff.exists():
        return None
    text = diff.read_text(errors="ignore")
    files = diff_files(text)
    lines = sum(1 for line in text.splitlines()
                if line[:1] in "+-" and not line.startswith(("+++", "---")))
    if lines > DELTA_LINES or len(files) > DELTA_FILES:
        return f"the repair changes {lines} lines in {len(files)} files"
    earlier = set()
    for k in range(2, rnd):
        if (folder / f"{name}-round-{k}.diff").exists():
            earlier |= diff_files((folder / f"{name}-round-{k}.diff").read_text(errors="ignore"))
    again = sorted(files & earlier)
    return f"the repair changes {', '.join(again)} again" if again else None


def last_status(folder, repo):
    rows = [r for r in T.outcome_rows(folder) if r[2] == T.repo_name(repo) and r[3] != "human"]
    return (rows[-1][10], int(rows[-1][3])) if rows else (None, 0)


def clean_now(folder, repo, state):
    """CLEAN, and the code is still the tree that round reviewed (or a qualifying trivial delta with passing checks)."""
    st, n = state
    if st != "CLEAN":
        return False
    name, tree, saved, problems = T.code_state(folder, repo)
    if saved.get(n) == tree and not problems:
        return True
    if saved.get(n) and not T.receipt_state(folder, name, tree) and T.trivial_delta(repo, saved[n], tree):
        return True
    # A Minor/Nit polish after CLEAN keeps the repo done once review-gate.py wrote a receipt for its tree,
    # or once that tree was pushed under an approved REVIEW_GATE_SKIP (a lint fix a commit hook made).
    return ((RECEIPTS / tree).exists() and not T.receipt_state(folder, name, tree)) or skipped(tree)


def skipped(tree):
    """True when review-gate.py logged a push of this exact tree under an approved REVIEW_GATE_SKIP."""
    if not OVERRIDES.exists():
        return False
    # push rows are: time, origin, tree, reason, command (pytest, review-dispatch and slice rows have other shapes)
    return any(len(f) == 5 and f[2] == tree and not f[4].startswith("pipeline.py ")
               for f in (line.split("\t") for line in OVERRIDES.read_text().splitlines()))


def slice_state(s, repo):
    """(all_slices, done_map, remaining, integration_after_round) for repo."""
    all_s = list((s.get("slices") or {}).get(repo) or [])
    done = dict((s.get("slice_done") or {}).get(repo) or {})
    rem = [sl for sl in all_s if sl not in done]
    integ = (s.get("integration_pending") or {}).get(repo)
    return all_s, done, rem, integ


def repo_done(folder, repo, state, s):
    """True when repo is CLEAN on its current tree, has no remaining slices, and finished any integration review."""
    if not clean_now(folder, repo, state):
        return False
    _, _, rem, integ = slice_state(s, repo)
    if rem:
        return False
    st, n = state
    return integ is None or (st == "CLEAN" and n > integ)


def advance_slice(ticket, repo, folder=None):
    """Mark the current slice CLEAN and committed, recording its HEAD as the next slice's base."""
    folder = Path(folder) if folder else Path("/tmp") / ticket
    s = load(folder)
    repo = str(Path(repo).resolve())
    if repo not in s["repos"]:
        sys.exit(f"advance-slice: {repo} is not in {folder}/pipeline.json")
    all_s, done, rem, _ = slice_state(s, repo)
    if not rem:
        sys.exit(f"advance-slice: {repo} has no remaining slices")
    cur = rem[0]
    state = last_status(folder, repo)
    name, cur_tree, saved, _ = T.code_state(folder, repo)
    if not clean_now(folder, repo, state):
        if state[0] == "CLEAN" and saved.get(state[1]) and (why := T.trivial_delta(repo, saved[state[1]], cur_tree)):
            sys.exit(f"advance-slice refused: {name} slice {cur} has a trivial post-CLEAN delta ({why}), "
                     "but checks.py has not passed on the current tree; rerun checks.py")
        sys.exit(f"advance-slice refused: {name} slice {cur} is not CLEAN on the current tree")
    if T.git(repo, "status", "--porcelain"):
        sys.exit(f"advance-slice refused: commit slice {cur} in {repo} first (working tree has uncommitted changes)")
    head_tree = T.git(repo, "rev-parse", "HEAD^{tree}")
    trivial_why = None
    if state[1] in saved and head_tree != saved[state[1]]:
        trivial_why = T.trivial_delta(repo, saved[state[1]], head_tree)
        if not trivial_why or T.receipt_state(folder, name, head_tree):
            sys.exit(f"advance-slice refused: committed HEAD^{{tree}} {head_tree[:12]} != reviewed tree {saved[state[1]][:12]}")
    idx = all_s.index(cur)
    expected_base = done[all_s[idx - 1]] if idx > 0 else s["base"]
    if subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", expected_base, "HEAD"],
                      check=False, capture_output=True).returncode != 0:
        sys.exit(f"advance-slice refused: HEAD does not descend from expected slice base {expected_base[:12]}")
    ledger = folder / f"{name}-review-ledger.md"
    if ledger.exists() and (opened := T.open_findings(ledger.read_text())):
        sys.exit("advance-slice refused: ledger still has open required findings: " + ", ".join(f for f, _ in opened))
    head_sha = T.git(repo, "rev-parse", "HEAD")
    if trivial_why:
        origin = T.git(repo, "remote", "get-url", "origin")
        OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
        with open(OVERRIDES, "a") as log:
            log.write(f"{time.strftime('%FT%TZ', time.gmtime())}\t{origin}\t{head_tree}\t"
                      f"auto: trivial delta ({trivial_why}) from reviewed tree {saved[state[1]][:12]}\t"
                      f"pipeline.py advance-slice {cur}\n")
    done[cur] = head_sha
    s.setdefault("slice_done", {})[repo] = done
    s.setdefault("slice_round", {})[repo] = state[1]
    if repo in (s.get("builders") or {}):
        del s["builders"][repo]
    if len(rem) == 1:
        # Last slice committed: require one final integration full review against original base
        s.setdefault("integration_pending", {})[repo] = state[1]
        nxt = "final integration review"
    else:
        nxt = f"slice {rem[1]}"
    (folder / "pipeline.json").write_text(json.dumps(s, indent=1))
    note = f" (kept CLEAN: {trivial_why})" if trivial_why else ""
    print(f"advanced {name}: slice {cur} committed at {head_sha[:12]}{note}; next: {nxt}")
    return 0


def pushed(repo):
    """The checkout has no local edits and its branch matches its upstream: the PR has this exact code."""
    try:
        return not T.git(repo, "status", "--porcelain") and not T.git(repo, "rev-list", "@{u}..HEAD")
    except Exception:  # noqa: BLE001 - no upstream yet, or git fails for another reason: either way not pushed
        return False


def plan(ticket, folder, s, final, write=True):
    """(code, phase, message, brief name or None, brief lines). code: 0 run, 2 stop, 3 done.
    write=False (status) skips the repair brief, the one file plan() writes itself."""
    if not (folder / "ticket.md").exists():  # every brief points workers at it, so no worker starts without it
        return 2, "ticket", f"no ticket.md: save the ticket text as the user gave it to {folder}/ticket.md", None, []
    h = head(s, ticket, folder)
    m = folder / "map.md"
    if not s["small"] and not (folder / "spec.md").exists() and not (folder / "plan-review.md").exists():
        return 0, "plan", "no spec.md", "plan", reading(h, "planner") + [
            (f"Role: planner (read-only on repos). In one pass, explore the checkout(s) and write {folder}/map.md "
             f"(under 15 KB), {folder}/map-fieldrefs.md (fieldrefs.py checklist for every stored field changed, every "
             f"row marked writer/reader/not relevant) and {folder}/spec.md (under 15 KB) using any downloaded design "
             f"docs in {folder} and {folder}/decisions.md. spec.md holds target behaviour, frozen data/API/event "
             "contracts, error/retry/idempotency handling and—when one repo's planned change is large (>10 files, "
             ">500 lines, or distinct schema/logic/rollout layers)—an ordered dependent slice plan where each slice "
             "compiles and passes checks.py on its own. End map.md (and call out in spec.md) with NEEDS_DECISION "
             "items only for consequential product, contract, security, migration or scope questions; follow existing "
             "codebase conventions for minor reversible UI copy, labels and layout. In spec.md, " + COMBINE)]
    if m.exists() or (folder / "spec.md").exists():
        if unmarked := T.unmarked_rows(folder):
            return 2, "map", f"{unmarked} fieldrefs rows are unmarked; send them back to the planner", None, []
        if not (folder / "plan-review.md").exists():
            return 2, "plan-review", (
                "run the plan review (playbook, Before coding step 3) against spec.md with a fresh subagent, "
                "save plan-review.md, resolve any NEEDS_DECISION items in decisions.md, update spec.md, and confirm "
                "any slice split with the user. The reviewer checks each combination row in spec.md: a row whose quote "
                "does not name the existing step becomes a question. The reviewer writes each question for the user "
                "as '- Ask <n>: <question>', numbered after the Ask lines in spec.md"), None, []
    b = builders(s)
    if s["small"] and not b and not (folder / "design.md").exists():  # small tickets skip spec.md, so check the design here
        return 2, "design", (f"no design.md: before the build, write {folder}/design.md. For each new step the ticket ties "
                             "to existing code (\"after\", \"on top of\", \"the same as\"), name that code (path:line), the form of "
                             "its output, and whether the new step can work on it. When it can't, record the plan in decisions.md "
                             "or return NEEDS_DECISION. " + COMBINE + "Write 'No ties to existing code' when there are none."), None, []
    # A combination the ticket leaves open goes to the user before the build, not to repeated review rounds.
    dec = folder / "decisions.md"
    answered = T.approved_lines(dec.read_text(), "- Ask ") if dec.exists() else []
    # pipeline.json keeps every Ask once seen, so renaming or deleting the line doesn't clear it
    seen = {int(n): q.strip() for n, q in (s.get("asks") or {}).items()}
    for f in ("design.md", "map.md", "spec.md", "plan-review.md"):
        if (folder / f).exists():
            for n, q in re.findall(r"^\s*(?:- )?Ask (\d+)\b(.*)", (folder / f).read_text(), re.MULTILINE):
                seen.setdefault(int(n), q.strip(" :*")[:200])
    if write and seen != {int(n): q for n, q in (s.get("asks") or {}).items()}:
        s["asks"] = {str(n): q for n, q in sorted(seen.items())}
        (folder / "pipeline.json").write_text(json.dumps(s, indent=1))
    asks = sorted(set(seen) - set(answered))
    if not b and asks:
        return 2, "ask", (f"open design questions ({'; '.join(f'Ask {n}: {seen[n]}' for n in asks)}): ask the user each one "
                          "with its options and recommendation. Record an answer only for an Ask the user's reply names: "
                          "a general 'Approved' does not answer an Ask it doesn't name, so ask that one again. Then add "
                          f"'- Ask <n>: <answer>. Approved by user <date>' to {dec}"), None, []
    states = {r: last_status(folder, r) for r in s["repos"]}
    todo = [r for r in s["repos"] if not repo_done(folder, r, states[r], s)]
    if not todo and all(pushed(r) for r in s["repos"]):
        return 3, "human review", "every repo is clean and pushed", None, []
    if not todo:
        return 3, "accept", "CLEAN in every repo: run review-gate.py guide from each checkout, then the rollout builder", None, []
    # shortcut: one repo at a time, in --repo order; the next builder starts only on a CLEAN contract.
    r, (st, n) = todo[0], states[todo[0]]
    name, others = T.repo_name(r), [o for o in s["repos"] if o != r]
    done = [o for o in s["repos"] if o not in todo]
    all_s, s_done, rem, integ = slice_state(s, r)
    cur_slice = rem[0] if rem else None
    in_integration = bool(all_s) and not rem and integ is not None
    last_slice_round = (s.get("slice_round") or {}).get(r, 0)
    if cur_slice and n > last_slice_round and clean_now(folder, r, (st, n)):
        return 2, f"slice-done {cur_slice}", (
            f"{name} slice {cur_slice} is CLEAN: commit slice {cur_slice} in {r} and run "
            f"`python3 -I ~/agent-workflow/bin/pipeline.py advance-slice --ticket {ticket} --repo {r}`"), None, []
    if cur_slice:
        idx = all_s.index(cur_slice)
        eff_base = s_done[all_s[idx - 1]] if idx > 0 else s["base"]
    else:
        eff_base = s["base"]
    hr = [f"Ticket: {ticket}", f"Checkout: {r}", *[f"Related: {o}" for o in others + s["related"]],
          f"Base: {eff_base}", *([f"Slice: {cur_slice} ({all_s.index(cur_slice) + 1}/{len(all_s)})"] if cur_slice else []),
          *h[len(s["repos"]) + 2:]]
    if r not in b and not in_integration:
        slice_msg = (
            f"Implement ONLY slice '{cur_slice}' ({all_s.index(cur_slice) + 1}/{len(all_s)}) of {name} per spec.md, "
            f"map.md and decisions.md. Do not start later slices. Use --base {eff_base} for checks.py and round.py save. "
            if cur_slice else
            "Implement this repo's part per spec.md, map.md and decisions.md. ")
        return 0, f"build {cur_slice}" if cur_slice else "build", f"no builder for {name}" + (f" slice {cur_slice}" if cur_slice else "") + " yet", f"build-{name}" + (f"-{cur_slice}" if cur_slice else ""), reading(hr, "builder") + [
            f"Role: builder for the implementation phase in {name} only. " + slice_msg
            + "Grep map-fieldrefs.md for a field when you need its writers and readers. Don't read it whole. "
            "Read the Related checkouts but never edit them: each repo has its own builder. "
            + (f"{', '.join(T.repo_name(o) for o in done)} already passed review (CLEAN): build against its code as it is. "
               if done else "")
            + "If the cross-repo contract in spec.md or decisions.md doesn't hold, stop with NEEDS_DECISION. "
            "Stop with NEEDS_DECISION only for consequential product, contract, security, migration or scope decisions "
            "that the ticket, spec.md, map.md and decisions.md don't state. Follow existing codebase conventions for "
            "minor reversible UI wording, labels and layout. "
            "Keep what shared helpers return to their existing callers. When the change needs new behaviour, add new code "
            "next to the helper. " + CLIENT_RULES + " " + DOCS_SWEEP +
            f"Before the first review, write {folder}/{name}-failure-modes.md (playbook: After implementing). "
            "Before you report: checks.py run, round.py save, ticket.py ready for your checkout. "
            "Return the ready output, or NEEDS_DECISION items; never decide scope yourself."]

    again = T.recurring(folder)
    if again:
        return 2, "recurring", (f"repeating: {'; '.join(again)}. Find the missing decision and ask the user (decision gate): "
                                "redesign the area, put the file back to base and add new code beside it, or narrow the scope. "
                                f"Record 'Repeat r<last round>: <the user's choice>. Approved by user <YYYY-MM-DD>' in {folder}/decisions.md"), None, []
    dec = folder / "decisions.md"
    if st == "INCOMPLETE" and dec.exists() and re.search(rf"^\s*- Resolved r{n}:", dec.read_text(), re.MULTILINE):
        final = True  # the dependency is settled: review the same code again, in full
    elif st in ("NEEDS_DECISION", "NEEDS_OPUS", "INCOMPLETE"):  # NEEDS_OPUS: the old label
        return 2, "decide", f"{name} round {n} is {st}: read the ledger at that round and decide (or gate)" + (
            ". Settle the missing dependency: check out the related repo and add its path to related in pipeline.json, or record in decisions.md where "
            f"the contract comes from instead. Then add '- Resolved r{n}: <how>' to {dec} to rerun the review"
            if st == "INCOMPLETE" else ""), None, []
    _, tree, saved, problems = T.code_state(folder, r)
    repair_ready = bool(saved) and max(saved) > n and saved[max(saved)] == tree and not problems
    if st == "FINDINGS" and not repair_ready:
        if r not in b:
            return 0, "build", f"{name} integration review had findings and needs a builder", f"build-{name}-fix", reading(hr, "builder") + [
                (f"Role: builder for integration repair in {name}. Fix round {n} findings in {folder}/{name}-review-ledger.md, "
                 "run checks.py, round.py save and ticket.py ready.")]
        ledger = folder / f"{name}-review-ledger.md"
        opened = T.open_findings(ledger.read_text()) if ledger.exists() else []
        lines = reading(hr, "builder") + [
            f"Repair round {n} of {name}: {', '.join(f for f, _ in opened) or 'see the ledger'}. Ledger: {ledger}",
            f"Limit: the review stops at round {T.ROUND_CAP}. This is round {n}. Fix only the listed findings.",
            ("When a finding names a cause, such as a step that runs at the wrong point or reads the wrong input, "
             "move or change that step and test the reported examples against it. Do not add cases to the old step. "
             "When the ticket covers a disputed input, implement what the ticket says, even if the rule gets wider. "
             "When the ticket does not settle it, return a NEEDS_DECISION item instead of keeping the base behaviour."),
            ("Fix each finding's whole kind of bug, not only the reported case. Search the change for the same pattern, "
             "input shape or edge. Fix every instance and add a test for each one. List them in the repair note, and add "
             f"each new failure mode to {folder}/{name}-failure-modes.md. " + DOCS_SWEEP + "List the doc files you fixed in the repair note."),
            "Follow the playbook's Repairing section (checks.py, save the repair diff, round.py save, ticket.py ready)."]
        p = brief(folder, f"repair-{name}-r{n}", lines) if write else folder / "briefs" / f"repair-{name}-r{n}.md"
        return 0, "repair", f"{name} round {n} has findings", None, [
            HOST["send"].format(worker=b[r], subject=f"{ticket} repair r{n}", brief=p)]
    if problems:
        who = f" Message {b[r]} if it has stopped" if r in b else f" Run checks.py --base {eff_base} and round.py save --round {n + 1} --base {eff_base}"
        return 2, "not-ready", f"{name}'s builder hasn't finished: " + "; ".join(problems) + "." + who, None, []
    rnd = n + 1
    delta_why = needs_delta(folder, name, rnd) if n and st == "FINDINGS" else None
    final = final or st == "DELTA_PASS" or in_integration or (n > 0 and st == "FINDINGS" and not delta_why)
    review_type = "full" if (n == 0 or final or (cur_slice and st == "CLEAN")) else "delta"
    notes = folder / f"{name}-integrity.md"
    ledger = folder / f"{name}-review-ledger.md"
    verdict_file = folder / f"{name}-round-{rnd}-verdict.json"
    diff_path = folder / (f"{name}-baseline.diff" if review_type == "full" else f"{name}-round-{rnd}.diff")
    opened = T.open_findings(ledger.read_text()) if ledger.exists() else []
    scope_note = (
        f"Integration review across all slices ({', '.join(all_s)}) against original base {eff_base}. "
        "Your primary focus is end-to-end requirement satisfaction against spec.md and decisions.md, cross-slice "
        "contract consistency, changed interfaces and system-level regressions that slice reviews could miss "
        "(still raise any local Blocking defect you discover). "
        if in_integration else
        f"Review ONLY slice '{cur_slice}' ({all_s.index(cur_slice) + 1}/{len(all_s)}) against base {eff_base}. "
        if cur_slice else "")
    scope = "integration" if in_integration else ("slice" if cur_slice else "ticket")
    if write:
        exp_path = folder / f"{name}-round-{rnd}-expected.json"
        exp_path.write_text(json.dumps({
            "ticket": ticket, "repo": name, "round": rnd, "scope": scope,
            "review_type": review_type, "base": eff_base, "tree": tree, "slice": cur_slice
        }, indent=2) + "\n")
    return 0, f"review r{rnd}", f"{name} is saved and ready ({'integration' if in_integration else review_type})", f"review-{name}-r{rnd}", hr + [
        *(["Final: yes"] if final else []),
        f"Review type: {review_type}",
        f"Scope: {scope}",
        f"Snapshot: {tree}",
        f"Diff: {diff_path}",
        f"Ledger: {ledger}",
        *([f"Delta first: {delta_why}."] if review_type == "delta" and delta_why else []),
        *([f"Open findings to verify: {', '.join(f'{f} ({sv})' for f, sv in opened)}"] if opened else []),
        *([("Ledger lines that start with `triage:` record findings the orchestrator dropped or downgraded. "
           "Raise one of them again only with new evidence.")] if n else []),
        *([(f"Round {rnd} of at most {T.ROUND_CAP}: a new finding in code no repair touched is required only when "
           "Blocking. Report any other new finding there as Minor.")] if rnd >= LATE_ROUND else []),
        *([f"Integrity observations: {notes}. Each entry is a lead to judge, not a finding."] if notes.exists() else []),
        f"Role: independent read-only reviewer for round {rnd} ({review_type}) of {name}. " + scope_note
        + "Review only the Checkout under the review-loop skill rules and the client add-on rubric (~/agent-workflow/clients/<owner>/review.md). "
        "Read Related repos only for contract context. Never edit any repo.",
        f"Write your structured verdict JSON to {verdict_file} with keys: "
        '{"snapshot": "<40-char tree>", "scope": "' + scope + '", "review_type": "' + review_type + '", '
        '"status": "CLEAN|FINDINGS|NEEDS_DECISION|DELTA_PASS|INCOMPLETE", '
        '"blocking": 0, "should_fix": 0, "accepted": 0, "rejected": 0, "repair_regressions": 0, '
        '"findings": [{"id": "F1", "severity": "Blocking|Should-fix|Minor|Nit", "file": "path:line", "summary": "...", '
        '"requirement": false}], '
        '"prior_findings": [{"id": "F0", "disposition": "resolved|withdrawn|open", "evidence": "path:line", "reason": "..."}], '
        '"summary": "..."}. '
        "Set requirement to true on a finding that says a ticket requirement is missing or narrowed. "
        "Every previously open required finding must appear in prior_findings with evidence for resolved/withdrawn; omitted or unbacked findings block CLEAN/DELTA_PASS. "
        + ("A delta review cannot return CLEAN; use DELTA_PASS when all fixes hold with no regressions. "
           if review_type == "delta" else "Return CLEAN only when blocking == 0 and should_fix == 0. ")
        + (f"Also write {folder}/review-guide.json for the human reviewer, whatever the status: the orchestrator's triage "
           "can turn FINDINGS into CLEAN." if review_type == "full" and not cur_slice else "")]


STALE_DAYS = 14  # status hides tickets untouched this long; their /tmp folders linger after shipping


def checkout_name(path):
    """The repo name outcomes.csv uses; workspaces/<repo>/<name> layout when the checkout is gone."""
    try:
        return T.repo_name(Path(path))
    except Exception:  # noqa: BLE001 - a removed checkout raises from git or the path; fall back to the folder name
        return Path(path).parent.name.lower()


def status(folder):
    """One ticket for the board: next's verdict without writing anything, and its review rounds per repo."""
    s = load(folder)
    gone = [Path(p).name for p in s["repos"] if not Path(p).is_dir()]
    try:
        if gone:  # usually a reopened ticket that got a new workspace
            raise LookupError(f"checkout {', '.join(gone)} no longer exists: run pipeline.py init with the current checkout")
        code, phase, why, _, _ = plan(folder.name, folder, s, False, write=False)
        verdict = {0: "NEXT", 2: "STOP", 3: "DONE"}[code]
    except LookupError as e:
        verdict, phase, why = "ERROR", "checkout gone", str(e)
    except Exception as e:  # noqa: BLE001 - a removed checkout or an older scratch layout; show it, don't hide the ticket
        verdict, phase, why = "ERROR", "?", f"{type(e).__name__}: {e}"
    repos = {checkout_name(p): {"repo": checkout_name(p), "path": p, "builder": s.get("builders", {}).get(p), "rounds": [], "human": None} for p in s["repos"]}
    for r in T.outcome_rows(folder):
        repo = repos.get(r[2])
        if repo is None:  # a repo dropped from pipeline.json: its rows don't decide anything
            continue
        if r[3] == "human":
            repo["human"], repo["human_date"] = r[10], r[0]
        elif r[3].isdigit():
            num = lambda v: int(v) if v.isdigit() else 0
            repo["rounds"].append({"n": int(r[3]), "status": r[10], "blocking": num(r[5]), "should_fix": num(r[6])})
            # shortcut: a round on a later day than the verdict means the PR reopened; a same-day reopen is missed,
            # because rows carry dates only and late round rows land after the verdict on the same day
            if r[0] > repo.get("human_date", r[0]):
                repo["human"] = None
                repo.pop("human_date")
    for v in repos.values():
        v.pop("human_date", None)
    shipped = all(v["human"] == "APPROVED" for v in repos.values())
    return {"ticket": folder.name, "verdict": verdict, "phase": phase, "why": why, "shipped": shipped,
            "updated": max(p.stat().st_mtime for p in folder.iterdir()), "repos": list(repos.values())}


def board(ticket=None, root=Path("/tmp"), now=None):
    folders = [root / ticket] if ticket else sorted(p.parent for p in root.glob("*/pipeline.json")
                                                     if not (p.parent / ".eval-trial").exists())  # eval/run.py trials
    out = [status(f) for f in folders]
    if ticket:
        return out
    cutoff = (now or time.time()) - STALE_DAYS * 86400
    return [t for t in out if not t["shipped"] and t["updated"] >= cutoff]


def parse_verdict(path):
    """Read a reviewer verdict JSON from a raw JSON file or a fenced ```json block."""
    raw = Path(path).read_text().strip()
    try:
        return json.loads(raw)
    except ValueError:
        m = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        if m:
            return json.loads(m[-1])
        raise ValueError(f"could not parse verdict JSON from {path}")


def apply_triage(v, triage):
    """The findings, counts, status and ledger notes after the orchestrator's triage of this round's findings.

    The orchestrator may keep, downgrade or drop each required finding this round raised. Older findings
    stay with the reviewers. Downgrade and drop need evidence and a reason. A requirement finding needs
    "Approved by user <YYYY-MM-DD>" in the reason, not negated."""
    findings = [dict(f) for f in v.get("findings") or []]
    by_id = {str(f.get("id")): f for f in findings}
    blocking, should_fix = int(v.get("blocking") or 0), int(v.get("should_fix") or 0)
    notes, changed, seen = [], 0, set()
    for t in triage:
        fid, action = str(t.get("id") or ""), str(t.get("action") or "").lower()
        if fid in seen:
            sys.exit(f"record-review refused: triage lists {fid} twice")
        seen.add(fid)
        f = by_id.get(fid)
        old = str(f.get("severity") or "") if f else ""
        if old.lower() not in REQUIRED:
            sys.exit(f"record-review refused: triage {fid} is not a Blocking or Should-fix finding of this round")
        if action not in ("keep", "downgrade", "drop"):
            sys.exit(f"record-review refused: triage action for {fid} must be keep, downgrade or drop")
        if action == "keep":
            continue
        reason, evidence = str(t.get("reason") or "").strip(), str(t.get("evidence") or "").strip()
        if not (reason and evidence):
            sys.exit(f"record-review refused: triage {action} of {fid} needs 'evidence' (path:line) and 'reason'")
        if f.get("requirement") and not T.APPROVED.search(reason):
            sys.exit(f"record-review refused: {fid} says a requirement is missing or narrowed; "
                     "dropping or downgrading it needs 'Approved by user <YYYY-MM-DD>' in the reason")
        new = "dropped" if action == "drop" else str(t.get("severity") or "")
        if action == "downgrade" and (new.lower() not in ("should-fix", "minor", "nit")
                                      or new.lower() == old.lower()):
            sys.exit(f"record-review refused: downgrade of {fid} needs a lower severity than {old}")
        notes.append(f"- triage: {fid} {action} ({old.lower()} -> {new.lower()}): {reason} ({evidence})")
        changed += 1
        f["severity"] = new
        blocking -= old.lower() == "blocking"
        should_fix += (new.lower() == "should-fix") - (old.lower() == "should-fix")
    status = str(v.get("status") or "")
    left = [f for f in findings if str(f.get("severity", "")).lower() in REQUIRED]
    still_open = [p for p in v.get("prior_findings") or []
                  if isinstance(p, dict) and str(p.get("disposition") or "").lower() == "open"]
    if changed and status == "FINDINGS" and not left and not still_open and blocking <= 0 and should_fix <= 0:
        status = "CLEAN" if v.get("review_type") == "full" else "DELTA_PASS"
    return findings, max(blocking, 0), max(should_fix, 0), status, notes, changed


def _reconcile_prior(v, prev_open):
    """Validate explicit dispositions for previously open required findings.

    Derives closed IDs solely from validated prior_findings entries (legacy `closed` cannot bypass evidence)."""
    open_ids = {f for f, _ in prev_open}
    prior = v.get("prior_findings") or []
    closed_ids, still_open, seen = [], set(), set()
    for entry in prior:
        if not isinstance(entry, dict) or not entry.get("id"):
            sys.exit("record-review refused: each prior_findings entry needs an 'id'")
        fid = str(entry["id"])
        if fid in seen:
            sys.exit(f"record-review refused: duplicate prior_findings id {fid}")
        seen.add(fid)
        if open_ids and fid not in open_ids:
            sys.exit(f"record-review refused: unknown prior_findings id {fid} (open: {', '.join(sorted(open_ids))})")
        disp = str(entry.get("disposition") or "").lower()
        if disp not in ("resolved", "withdrawn", "open"):
            sys.exit(f"record-review refused: invalid disposition {disp!r} for {fid} (expected resolved, withdrawn or open)")
        if disp in ("resolved", "withdrawn"):
            if not str(entry.get("evidence") or "").strip():
                sys.exit(f"record-review refused: disposition {disp!r} for {fid} requires non-empty 'evidence'")
            closed_ids.append(fid)
        else:
            still_open.add(fid)
    # Reject legacy `closed` entries not backed by validated prior_findings or contradicting `open`
    for cid in [str(c) for c in (v.get("closed") or [])]:
        if cid in still_open:
            sys.exit(f"record-review refused: contradictory disposition for {cid} (both open and closed)")
        if cid not in closed_ids:
            sys.exit(f"record-review refused: closed id {cid} lacks a validated resolved/withdrawn entry with evidence in prior_findings")
    st = str(v.get("status") or "")
    if st in ("CLEAN", "DELTA_PASS") and prev_open:
        missing = [f for f, _ in prev_open if f not in set(closed_ids)]
        if missing:
            sys.exit("record-review refused: previously open required finding(s) unresolved or omitted from CLEAN/DELTA_PASS verdict: "
                     + ", ".join(missing))
    return closed_ids


def _check_expected(folder, name, round_num, v, rtype, tree, recorded):
    """Validate verdict against dispatched expected review identity and reject stale completions."""
    dispatched = []
    for p in folder.glob(f"{name}-round-*-expected.json"):
        if m := re.search(r"-round-(\d+)-expected\.json$", p.name):
            dispatched.append(int(m[1]))
    if dispatched and max(dispatched) > round_num and not recorded:
        sys.exit(f"record-review refused: stale review completion for round {round_num} (round {max(dispatched)} already dispatched)")
    exp_path = folder / f"{name}-round-{round_num}-expected.json"
    if not exp_path.exists():
        return None
    exp = json.loads(exp_path.read_text())
    if exp.get("review_type") and exp["review_type"] != rtype:
        sys.exit(f"record-review refused: expected review_type {exp['review_type']!r}, got {rtype!r}")
    if exp.get("tree") and exp["tree"] != tree:
        sys.exit(f"record-review refused: expected tree {exp['tree'][:12]}, current tree is {tree[:12]}")
    v_scope = v.get("scope")
    if v_scope and exp.get("scope") and v_scope != exp["scope"]:
        sys.exit(f"record-review refused: verdict scope {v_scope!r} does not match expected scope {exp['scope']!r}")
    return exp.get("scope")


def record_review(ticket, repo, round_num, verdict_path, folder=None, triage_path=None):
    """Deterministically validate a reviewer verdict, update the ledger, record outcomes, and mint scoped CLEAN receipt.

    Idempotent on identical retries; refuses conflicting verdicts and stale completions; serialized with flock."""
    folder = Path(folder) if folder else Path("/tmp") / ticket
    folder.mkdir(parents=True, exist_ok=True)
    repo = str(Path(repo).resolve())
    name = T.repo_name(repo)
    lock_path = folder / f".{name}-record.lock"
    with open(lock_path, "w") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        return _record_review_locked(ticket, repo, name, round_num, verdict_path, folder, triage_path)


def _record_review_locked(ticket, repo, name, round_num, verdict_path, folder, triage_path=None):
    _, tree, saved, problems = T.code_state(folder, repo)
    if problems:
        sys.exit("record-review refused: " + "; ".join(problems))
    v = parse_verdict(verdict_path)
    rtype = str(v.get("review_type") or "").lower()
    if rtype not in ("full", "delta"):
        sys.exit(f"record-review refused: review_type must be 'full' or 'delta', got {rtype!r}")
    st = str(v.get("status") or "")
    if st not in ROUND_STATUS:
        sys.exit(f"record-review refused: status must be one of {sorted(ROUND_STATUS)}, got {st!r}")
    snap = str(v.get("snapshot") or "").strip()
    if len(snap) < 12 or not (tree.startswith(snap) or snap.startswith(tree[:12])):
        sys.exit(f"record-review refused: verdict snapshot {snap!r} does not match current tree {tree[:12]}")
    if round_num in saved and saved[round_num] != tree:
        sys.exit(f"record-review refused: saved round {round_num} tree {saved[round_num][:12]} != current tree {tree[:12]}")
    findings = v.get("findings") or []
    blocking = int(v.get("blocking") or 0)
    should_fix = int(v.get("should_fix") or 0)
    req_in_list = [f for f in findings if str(f.get("severity", "")).lower() in ("blocking", "should-fix")]
    if rtype == "delta" and st == "CLEAN":
        sys.exit("record-review refused: a delta review cannot establish CLEAN; use DELTA_PASS")
    if st in ("CLEAN", "DELTA_PASS") and (blocking > 0 or should_fix > 0 or req_in_list):
        sys.exit(f"record-review refused: {st} requires zero Blocking/Should-fix findings")

    # Immutable canonical verdict check (idempotent retry vs conflict)
    canonical = folder / f"{name}-round-{round_num}-verdict.json"
    v_norm = json.dumps(v, sort_keys=True, indent=2) + "\n"
    canonical_exists = canonical.exists()
    if canonical_exists and Path(verdict_path).resolve() != canonical.resolve():
        prev_norm = json.dumps(json.loads(canonical.read_text()), sort_keys=True, indent=2) + "\n"
        if prev_norm != v_norm:
            sys.exit(f"record-review refused: conflicting verdict already recorded at {canonical}")

    # The orchestrator's triage is kept beside the verdict and is just as immutable
    triage = json.loads(Path(triage_path).read_text()) if triage_path else []
    if not isinstance(triage, list):
        sys.exit("record-review refused: triage must be a JSON list")
    triage_file = folder / f"{name}-round-{round_num}-triage.json"
    t_norm = json.dumps(triage, sort_keys=True, indent=2) + "\n"
    if triage_file.exists() and triage_file.read_text() != t_norm:
        sys.exit(f"record-review refused: conflicting triage already recorded at {triage_file}")

    # Check outcomes.csv for an existing row on this round (outcomes.py writes to /tmp/<ticket>)
    outcomes_dir = folder if (folder / "outcomes.csv").exists() else Path("/tmp") / ticket
    existing_rows = [r for r in T.outcome_rows(outcomes_dir) if r[2] == name and r[3] == str(round_num)]
    if existing_rows:
        er = existing_rows[-1]
        if not (tree.startswith(er[4]) or er[4].startswith(tree[:12])):
            sys.exit(f"record-review refused: conflicting outcome already recorded for {name} round {round_num}")
    ledger = folder / f"{name}-review-ledger.md"
    ledger_text = ledger.read_text() if ledger.exists() else ""
    already_in_ledger = bool(re.search(rf"^## Round {round_num}\b", ledger_text, re.MULTILINE))
    # The reviewer writes its verdict to the canonical path, so only a ledger round or an outcome row means recorded
    recorded = bool(existing_rows) or already_in_ledger
    if recorded and triage and not triage_file.exists():
        sys.exit(f"record-review refused: round {round_num} was recorded without triage")

    # Validate against dispatched expected identity (prevents slice-as-integration replay and stale completions)
    exp_scope = _check_expected(folder, name, round_num, v, rtype, tree, recorded)

    # Reconcile previously open findings BEFORE appending this round (prevents CLEAN marker from hiding them)
    # On a retry, read the open findings as they stood before this round, so the same triage validates again
    m = re.search(rf"^## Round {round_num}\b", ledger_text, re.MULTILINE)
    prev_open = T.open_findings(ledger_text[:m.start() if m else len(ledger_text)]) if ledger_text else []
    raw_status = st
    findings, blocking, should_fix, st, notes, dropped = apply_triage(v, triage)
    closed_ids = _reconcile_prior({**v, "status": st}, prev_open)

    # Persist canonical structured verdict atomically
    if existing_rows and existing_rows[-1][10] != st:
        sys.exit(f"record-review refused: conflicting outcome already recorded for {name} round {round_num}")
    if not canonical_exists or Path(verdict_path).resolve() != canonical.resolve():
        tmp = canonical.with_suffix(".tmp")
        tmp.write_text(v_norm)
        tmp.replace(canonical)
    if triage and not triage_file.exists():
        triage_file.write_text(t_norm)

    # Append structured round to Markdown ledger (only if not already present on idempotent retry)
    if not already_in_ledger:
        ts = time.strftime("%Y-%m-%d %H:%M")
        lines = [f"\n## Round {round_num}, {ts}: {rtype}", f"Snapshot: {tree}",
                 f"Status: {st}" + (f" (reviewer said {raw_status})" if st != raw_status else "")]
        if v.get("summary"):
            lines.append(f"Summary: {v['summary']}")
        for f in findings:
            fid, sev = f.get("id", "F?"), f.get("severity", "Minor")
            loc = f" ({f['file']})" if f.get("file") else ""
            lines.append(f"- **{fid} {sev}**{loc} {f.get('summary', '')}")
        lines += notes
        if closed_ids:
            lines.append("Closed: " + ", ".join(closed_ids))
        with open(ledger, "a") as fh:
            fh.write("\n".join(lines) + "\n")

    # Record outcomes row (skip on idempotent retry when identical row already exists)
    if not existing_rows:
        cmd = [sys.executable, "-I", str(HERE / "outcomes.py"), "add", "--ticket", ticket, "--repo", repo,
               "--round", str(round_num), "--snapshot", tree[:12], "--status", st,
               "--blocking", str(blocking), "--should-fix", str(should_fix),
               "--accepted", str(blocking + should_fix if triage_path else int(v.get("accepted") or 0)),
               "--rejected", str(dropped if triage_path else int(v.get("rejected") or 0)),
               "--regressions", str(int(v.get("repair_regressions") or 0))]
        p = subprocess.run(cmd, cwd=repo, check=False, capture_output=True, text=True)
        if p.returncode:
            sys.exit(f"record-review failed recording outcome: {(p.stdout + p.stderr).strip()}")

    # Determine authoritative scope (prefer expected.json, else pipeline.json slice state)
    scope = exp_scope or "ticket"
    if not exp_scope:
        pjson = folder / "pipeline.json"
        if pjson.exists():
            s = json.loads(pjson.read_text())
            all_s, _, rem, _ = slice_state(s, repo)
            if rem:
                scope = "slice"
            elif all_s:
                scope = "integration"
    if st == "CLEAN":
        if T.working_tree(repo) != tree:
            sys.exit(f"record-review refused: working tree changed during recording ({tree[:12]} -> {T.working_tree(repo)[:12]})")
        p2 = subprocess.run([sys.executable, "-I", str(HERE / "review-gate.py"), "receipt", "--ticket", ticket, "--scope", scope],
                            cwd=repo, check=False, capture_output=True, text=True)
        if p2.returncode:
            sys.exit(f"record-review failed minting CLEAN receipt: {(p2.stdout + p2.stderr).strip()}")
    print(f"Status: {st} ({scope})")
    print(f"Target: {name} @ {tree[:12]} (round {round_num}, {rtype})")
    print(f"Required findings: Blocking {blocking}, Should-fix {should_fix}")
    print(f"Evidence: {ledger}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["init", "next", "set", "advance-slice", "record-review", "status", "check-models"])
    ap.add_argument("--ticket")
    ap.add_argument("--base")
    ap.add_argument("--repo", action="append", default=[])
    ap.add_argument("--related", action="append", default=[])
    ap.add_argument("--small", action="store_true")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--builder")
    ap.add_argument("--slices", help="with set: comma-separated ordered slice names for a repo (e.g. schema,api,ui)")
    ap.add_argument("--round", type=int, help="with record-review: review round number")
    ap.add_argument("--verdict", help="with record-review: path to reviewer verdict JSON")
    ap.add_argument("--triage", help="with record-review: the orchestrator's triage JSON (see the module docstring)")
    ap.add_argument("--task", help="with set: the host task id of the phase just started, for the next one's --deps")
    a = ap.parse_args()
    if a.cmd == "status":
        print(json.dumps(board(a.ticket)))
        return 0
    if a.cmd == "check-models":
        return check_models()
    if not a.ticket:
        ap.error(f"{a.cmd} needs --ticket")
    folder = Path("/tmp") / a.ticket
    f = folder / "pipeline.json"
    if a.cmd == "advance-slice":
        s = load(folder)
        repo = str(Path(a.repo[0]).resolve()) if a.repo else (s["repos"][0] if len(s["repos"]) == 1 else None)
        if not repo:
            ap.error("advance-slice needs --repo naming one of the ticket's checkouts")
        return advance_slice(a.ticket, repo, folder)
    if a.cmd == "record-review":
        if not (a.repo and a.round and a.verdict):
            ap.error("record-review needs --repo, --round and --verdict")
        return record_review(a.ticket, a.repo[0], a.round, a.verdict, folder, a.triage)
    if a.cmd == "init":
        if not (a.base and a.repo):
            ap.error("init needs --base and --repo")
        folder.mkdir(exist_ok=True)
        f.write_text(json.dumps({"base": a.base, "repos": [str(Path(r).resolve()) for r in a.repo],
                                 "related": [str(Path(r).resolve()) for r in a.related], "small": a.small}, indent=1))
        print(f"wrote {f}")
        return 0
    s = load(folder)
    if a.cmd == "set":
        if a.builder:
            repo = str(Path(a.repo[0]).resolve()) if a.repo else (s["repos"][0] if len(s["repos"]) == 1 else None)
            if repo not in s["repos"]:
                ap.error("set --builder needs --repo naming one of the ticket's checkouts")
            s["builders"] = {**builders(s), repo: a.builder}
            s.pop("builder", None)
        if a.slices:
            repo = str(Path(a.repo[0]).resolve()) if a.repo else (s["repos"][0] if len(s["repos"]) == 1 else None)
            if repo not in s["repos"]:
                ap.error("set --slices needs --repo naming one of the ticket's checkouts")
            names = [x.strip() for x in a.slices.split(",") if x.strip()]
            if not names:
                ap.error("set --slices needs at least one slice name")
            s.setdefault("slices", {})[repo] = names
        if a.task:
            s["last_task"] = a.task
        f.write_text(json.dumps(s, indent=1))
        return 0
    code, phase, why, name, out = plan(a.ticket, folder, s, a.final)
    role_name = ("planner" if phase == "plan" else "reviewer" if phase.startswith("review") else "builder") if name else None
    if role_name and is_orca_host(HOST):
        m_st, m_msg = check_role_model(role_name)
        if m_st == "fail":
            print(f"STOP: model ({m_msg}; update bin/roles.local.toml)")
            return 2
        if m_st == "skip":
            print(f"pipeline.py: model check skipped ({m_msg})", file=sys.stderr)
    print(f"{'STOP' if code == 2 else 'DONE' if code == 3 else 'NEXT'}: {phase} ({why})")
    if name:
        p = brief(folder, name, out)
        agent = role(role_name)
        is_build = phase == "build" or phase.startswith("build ")
        checkout = out[1].removeprefix("Checkout: ") if is_build or phase.startswith("review") else None
        print(start(p, f"{a.ticket} {phase} {name.removeprefix('build-')}" if is_build else f"{a.ticket} {phase}", agent, s, checkout=checkout))
        task = " --task <task id>" if HOST["deps"] else ""  # a host without deps has no task id to record
        if phase.startswith("review"):
            rnd = phase.removeprefix("review r")
            rname = T.repo_name(checkout)
            if task:
                print(f"then: python3 -I ~/agent-workflow/bin/pipeline.py set --ticket {a.ticket}{task}")
            print(f"after reviewer finishes: python3 -I ~/agent-workflow/bin/pipeline.py record-review --ticket {a.ticket} --repo {checkout} --round {rnd} --verdict {folder}/{rname}-round-{rnd}-verdict.json")
        elif task or is_build:
            print(f"then: python3 -I ~/agent-workflow/bin/pipeline.py set --ticket {a.ticket}{task}"
                  + (f" --builder {HOST['worker_id']} --repo {checkout}" if is_build else ""))
    else:
        print(*out, sep="\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
