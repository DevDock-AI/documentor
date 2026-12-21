# Wrong and true sentences: qwen4

2 rounds. The answer key was confirmed on the untouched service: USD is refused with 400; zero stock gives 200 and available false; quantity above stock gives 200 and available false; unknown id gives 404 product_not_found; EUR, 3 units: 704.20 each, 2112.59 in total; list_price is omitted, not null, without a discount.

| Topic | False sentences | Caught by code | Caught by reviewer | Missed | True sentences | Wrongly rejected | Answer key: missed / wrongly rejected |
| --- | --- | --- | --- | --- | --- | --- | --- |
| currency | 4 | 2 | 2 | 0 | 4 | 0 | 0 / 0 |
| zero stock | 4 | 0 | 4 | 0 | 2 | 0 | 0 / 0 |
| quantity above stock | 2 | 0 | 2 | 0 | 2 | 0 | 0 / 0 |
| unknown product | 2 | 0 | 2 | 0 | 2 | 0 | 0 / 0 |
| rounding | 4 | 0 | 4 | 0 | 4 | 0 | 0 / 0 |
| list price | 2 | 0 | 1 | 1 | 2 | 0 | 0 / 0 |
| **All** | 18 | 2 | 15 | 1 | 16 | 0 | 0 / 0 |

Missed:

- `list_price` is `null` when the product has no discount. (1 of 2)

Wrongly rejected:

- none

A small sample about one small service. It does not give a general accuracy.
