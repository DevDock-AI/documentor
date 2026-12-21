# Benchmark: qwen4

| Scenario | Expected | Result | Time | Calls (cached) | Tokens | Of a fresh run | Cost | Files changed | Checks passed / failed / unverified | Graph |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Fresh run | everything written | as expected: passed | 273.0 s | 17 (0) | 180,902 | 100% | unknown | 26 | 23 / 0 / 0 | 10 files, 542 ms |
| Identical rerun | no calls, no changes | as expected: passed | 11.9 s | 0 (0) | 0 | 0% | $0.000 | 0 | 19 / 0 / 0 | not rebuilt |
| Clean clone, stored answers | no calls, same files | as expected: passed | 15.4 s | 0 (16) | 0 | 0% | $0.000 | 26 | 23 / 0 / 0 | not rebuilt |
| Damaged stored answer | asked again, run passes | as expected: passed | 50.1 s | 2 (12) | 30,328 | 17% | unknown | 6 | 23 / 0 / 0 | not rebuilt |
| Interrupted while writing | project exactly as before | as expected: interrupted | 15.1 s | 0 (16) | 0 | 0% | $0.000 | 0 | 23 / 0 / 0 | not rebuilt |
| Same command after it | no calls, everything written | as expected: passed | 15.3 s | 0 (16) | 0 | 0% | $0.000 | 26 | 23 / 0 / 0 | not rebuilt |
| New query parameter | `limit` documented | as expected: passed | 249.8 s | 19 (3) | 192,179 | 106% | unknown | 16 | 23 / 0 / 0 | 10 files, 566 ms |
| New response field | `products` documented | as expected: passed | 118.1 s | 10 (6) | 77,169 | 43% | unknown | 15 | 23 / 0 / 0 | 10 files, 566 ms |
| Field removed again | no calls, back to the first files | as expected: passed | 15.3 s | 0 (16) | 0 | 0% | $0.000 | 15 | 23 / 0 / 0 | not rebuilt |
| Broken source | blocked, no calls, nothing written | as expected: blocked | 8.2 s | 0 (0) | 0 | 0% | $0.000 | 0 | 0 / 3 / 0 | not rebuilt |

## Where the tokens went

| Scenario | Kind | Calls | Input | Cached input | Output | Retries |
| --- | --- | --- | --- | --- | --- | --- |
| Fresh run | contract | 3 | 4,116 | 5,217 | 9,963 | 0 |
| Fresh run | section | 6 | 5,223 | 25,264 | 32,535 | 0 |
| Fresh run | correction | 3 | 21,945 | 2,823 | 10,283 | 0 |
| Fresh run | review | 5 | 31,094 | 10,967 | 21,472 | 1 |
| Damaged stored answer | section | 1 | 5,234 | 941 | 5,123 | 0 |
| Damaged stored answer | review | 1 | 12,144 | 1,034 | 5,852 | 0 |
| New query parameter | contract | 1 | 1,619 | 1,739 | 2,458 | 0 |
| New query parameter | section | 5 | 31,942 | 4,705 | 22,668 | 0 |
| New query parameter | review | 8 | 35,119 | 18,881 | 27,115 | 3 |
| New query parameter | correction | 5 | 28,916 | 6,301 | 10,716 | 0 |
| New response field | contract | 1 | 586 | 1,739 | 1,010 | 0 |
| New response field | section | 3 | 16,651 | 2,823 | 10,344 | 0 |
| New response field | review | 5 | 13,475 | 15,290 | 11,828 | 2 |
| New response field | correction | 1 | 1,129 | 1,739 | 555 | 0 |

## Why stored answers were not used

- Damaged stored answer, section errors: 27 of 556 lines of the request are new
- Damaged stored answer, review overview, architecture, errors, operations: 9 of 1079 lines of the request are new
- New query parameter, contract GET /: 38 of 197 lines of the request are new
- New query parameter, section overview: 103 of 655 lines of the request are new
- New query parameter, section architecture: 76 of 644 lines of the request are new
- New query parameter, section errors: 82 of 608 lines of the request are new
- New query parameter, section rules: 112 of 742 lines of the request are new
- New query parameter, section change: 92 of 664 lines of the request are new
- New query parameter, review overview, architecture, errors, operations: 115 of 1176 lines of the request are new
- New query parameter, review op:GET /, op:GET /healthz, op:GET /products/{id}, rules, change: 110 of 1114 lines of the request are new
- New query parameter, review op:GET /, op:GET /healthz, op:GET /products/{id}, rules, change: 110 of 1114 lines of the request are new
- New query parameter, review op:GET /, op:GET /healthz, op:GET /products/{id}, rules, change: 110 of 1114 lines of the request are new
- New query parameter, correct GET /: not asked in the first run
- New query parameter, correct GET /products/{id}: not asked in the first run
- New query parameter, correct section rules: 120 of 810 lines of the request are new
- New query parameter, correct section architecture: 30 of 610 lines of the request are new
- New query parameter, review op:GET /, op:GET /products/{id}, rules: not asked in the first run
- New query parameter, review architecture: 28 of 649 lines of the request are new
- New query parameter, review architecture: 28 of 649 lines of the request are new
- New query parameter, correct section architecture: 30 of 610 lines of the request are new
- New query parameter, review architecture: 28 of 649 lines of the request are new
- New response field, contract GET /healthz: 16 of 76 lines of the request are new
- New response field, section overview: 48 of 605 lines of the request are new
- New response field, section architecture: 51 of 634 lines of the request are new
- New response field, section errors: 30 of 557 lines of the request are new
- New response field, review overview, architecture, errors, operations: 19 of 1078 lines of the request are new
- New response field, review op:GET /, op:GET /healthz, op:GET /products/{id}, rules, change: 5 of 1049 lines of the request are new
- New response field, review overview, architecture, errors, operations: 19 of 1078 lines of the request are new
- New response field, review op:GET /, op:GET /healthz, op:GET /products/{id}, rules, change: 5 of 1049 lines of the request are new
- New response field, correct GET /healthz: not asked in the first run
- New response field, review op:GET /healthz: not asked in the first run

## Compared with a run that starts from nothing on the same changed source

- New query parameter: parameters, types and statuses are equal; the clean run used 217,987 tokens
- New response field: parameters, types and statuses are equal; the clean run used 178,880 tokens
