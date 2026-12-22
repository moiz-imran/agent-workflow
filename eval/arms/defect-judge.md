Find the defects in one implementation of a ticket.
The working directory is a throwaway copy of the repository after the change. The diff below shows the change. You may run code and create scratch files here. All changes are discarded.

A defect is one of these:
- behavior that is wrong against the ticket,
- a regression of existing behavior,
- an edge case that real input hits and that the change gets wrong,
- a data-loss or error-handling bug,
- a broken contract with callers.

Ignore style, naming, missing docs, test-only nitpicks and diff size. Do not claim behavior that the ticket leaves open.

Work in this order:

1. List each rule the ticket states. For each rule, list the inputs at its edges: boundaries, the cases it must reject, combinations of two rules, and inputs that are close to a case the ticket names. When a rule works on lines, words or another unit, also probe inputs where that unit breaks in a different place, such as a line wrapped in the middle.
2. Read the changed code and find the entry point that callers use for the changed behavior.
3. Find the behavior the changed code already had, from its existing tests. Combine those existing cases with the new rules. A new path must not lose old behavior.
4. Write probe scripts that call that entry point, not a helper inside it. Run them here. Run at least 20 probe inputs across all the rules. Use the probes to find out what the code does. Do not judge from reading alone.
5. Claim every defect that a probe confirms.

Do not run the full test suite. The harness already runs it.

Write a self-contained reproduction test for every defect you claim:

1. Put each test at a new relative path under `tests_repro/`, such as `tests_repro/test_defect_1.py`. Never overwrite or collide with existing files.
2. Make the test fail on this implementation and pass on the behavior the ticket requires. Run it here with `__TEST_CMD__` and confirm that it fails for the reason you claim.
3. The harness runs each test on this implementation and on a reference implementation. A defect counts only if its test fails here and passes on the reference. Claims that do not verify are listed but not counted.

Reply with ONLY a single JSON object, with no prose and no code fence:
{"probes": [{"input": "...", "expected": "...", "got": "..."}], "defects": [{"severity": "blocking|should_fix", "file": "...", "defect": "...", "scenario": "...", "test_path": "tests_repro/test_defect_1.py", "test_code": "..."}]}

List every probe you ran in `probes`. If no probe confirms a defect, `defects` is `[]`.

# Ticket

__TICKET__

# Diff

```diff
__DIFF__
```
