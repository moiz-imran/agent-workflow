Review your own change before it ships.

1. Run `git diff base` and read the whole diff against the ticket, and against SPEC.md when the repo has one.
2. Look for bugs, missed requirements and broken callers. Fix every problem that would block a merge.
3. Run the tests in the repo.
4. Commit your fixes and push with `git push origin main`.
