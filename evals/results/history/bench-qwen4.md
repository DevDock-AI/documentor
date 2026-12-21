# Benchmark: qwen4

| Scenario | Expected | Result | Time | Calls (cached) | Tokens | Cost | Files changed | Checks passed / failed / unverified |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Fresh run | passes, everything written | as expected: passed | 194.1 s | 13 (0) | 120,623 | unknown | 26 | 22 / 0 / 0 |
| Identical rerun | passes, no calls, no changes | as expected: passed | 12.0 s | 0 (0) | 0 | $0.000 | 0 | 18 / 0 / 0 |
| Corrupted cache | asks again only for the damaged answer, or for nothing if it is not needed | as expected: passed | 41.2 s | 2 (10) | 28,882 | unknown | 5 | 22 / 0 / 0 |
| Interrupted while writing | project exactly as before | as expected: interrupted | 15.1 s | 0 (12) | 0 | $0.000 | 0 | 22 / 0 / 0 |
| Same command after it | passes, stored answers are used | as expected: passed | 14.8 s | 0 (12) | 0 | $0.000 | 26 | 22 / 0 / 0 |
| New query parameter | `limit` documented, other contracts reused | as expected: passed | 153.2 s | 9 (4) | 122,318 | unknown | 16 | 22 / 0 / 0 |
| New response field | `products` documented, product contract reused | as expected: passed | 115.6 s | 9 (6) | 112,557 | unknown | 15 | 22 / 0 / 0 |
| Broken source | blocked before any call, nothing written | as expected: blocked | 8.8 s | 0 (0) | 0 | $0.000 | 0 | 0 / 3 / 0 |
