Review one implementation of a ticket in this repository.
The working directory holds the repository before the change (`base`). Read any code you need for context. Do not modify anything.

Find real defects in the diff: wrong behavior against the ticket, regressions of existing behavior, broken edge cases real input hits, data-loss or error-handling bugs, and contract breaks.
Ignore style, naming, missing docs, and test-only nitpicks. Ignore diff size.
If you are unsure whether a claim is a real defect, leave it out.

Write a self-contained reproduction test for every defect you claim:

1. Put each test at a new relative path under `tests_repro/`, such as `tests_repro/test_defect_1.py`. Never overwrite or collide with existing files.
2. Make the test fail on the implementation shown in the diff and pass on the reference behavior required by the ticket.
3. The harness runs each test using `__TEST_CMD__` on the arm's repo and on the reference implementation. A defect counts only if its test fails on the arm's repo and passes on the reference.

Reply with ONLY a single JSON object, with no prose and no code fence:
{"defects": [{"severity": "blocking|should_fix", "file": "...", "defect": "...", "scenario": "...", "test_path": "tests_repro/test_defect_1.py", "test_code": "..."}]}

If there are no defects, reply with:
{"defects": []}

# Ticket

__TICKET__

# Diff

```diff
__DIFF__
```
