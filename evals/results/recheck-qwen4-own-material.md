# Judging a corrected section: qwen4-own-material

3 rounds, the code of the section only.

| | Accepted | Rejected |
| --- | --- | --- |
| True sentences | 6 | 6 |
| False sentences | 4 | 8 |

Wrong verdicts:

- `handlers.healthz` answers with status 200 and the body `{"status":"ok"}`. (3 of 3)
- `handlers.index` serves `GET /healthz`. (1 of 3)
- `handlers.healthz` does not read the catalog store. (2 of 3)
- `handlers.healthz` serves `GET /healthz`. (1 of 3)
- `handlers.healthz` answers with status 503 when the catalog is empty. (1 of 3)
- `handlers.index` sets `in_stock` to true only when at least two items are in stock. (1 of 3)
- `handlers.healthz` returns the number of products. (1 of 3)

A small sample about one small service. It does not give a general accuracy.
