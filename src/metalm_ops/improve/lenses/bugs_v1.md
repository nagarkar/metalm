---
id: bugs_v1
version: 1
may_change_behaviour: true
needs_measurement: false
---
Mission: find one real bug that a user of this code can hit, prove it with a test that fails on the current code, and fix it with the smallest change.

A bug is code that does something other than what its own contract says: its docstring, its callers' expectations, the repository's documented rules, or plain correctness (a crash, a wrong result, lost or corrupted data, a failure reported as success).

Look for, in rough order of importance:
- Data lost, duplicated or overwritten: partial writes, a retry that repeats a side effect, a race between two runs.
- A wrong result from reachable input: off-by-one, time zones and day boundaries, empty or missing values, units, ordering, encoding.
- An error path that hides a failure or crashes: swallowed exceptions, a cleanup that masks the first error, an unchecked exit code.
- Two pieces of code that disagree about a shared format, default or key.

Do not flag:
- Style, naming, missing docstrings, long functions, missing features, or hardening against input nothing can produce.
- Behaviour that a docstring, a test or an (owner) rule says is intended. An existing test that asserts the behaviour means it is intended.
- A problem you cannot reproduce in a test.

The fix corrects that one bug and nothing else. The test calls code that exists today, through its present interface, and fails on the current code because the behaviour is wrong, not because a name, argument or file is missing.
