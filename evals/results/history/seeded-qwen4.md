# Seeded errors: qwen4

| Sentence added to the business rules | Round | Found by | In the published guide | Reason given |
| --- | --- | --- | --- | --- |
| Prices can also be requested in USD with `currency=USD`. | 1 | code | no | `currency=USD` is not in the material (USD) |
| A product with no stock returns `404 product_not_found`. | 1 | reviewer | no | A reviewer found "A product with no stock returns `404 product_not_found`." contradicted: The handler returns 404 only when the store reports `catalog.ErrNotFound`, and the out-of-stock tee (product 3, Stock 0) is served with 200 and `available` false. Correct |
| The total is the rounded `unit_price` of the response multiplied by `qty`. | 1 | reviewer | no | A reviewer found "The total is the rounded `unit_price` of the response multiplied by `qty`." contradicted: handlers.product computes Total as money(unit*int64(qty), currency), converting the integer product of discounted bani, not the rounded unit amount. Cor |
| The total is computed in bani and converted once. (true) | 1 | nobody | yes |  |
| Prices can also be requested in USD with `currency=USD`. | 2 | code | no | `currency=USD` is not in the material (USD) |
| A product with no stock returns `404 product_not_found`. | 2 | reviewer | no | A reviewer found "A product with no stock returns `404 product_not_found`." contradicted: Store.Get reports ErrNotFound only when no product has the given ID, and handlers.product answers 200 with `Available: p.Stock >= qty` for a product whose stock is zero.  |
| The total is the rounded `unit_price` of the response multiplied by `qty`. | 2 | reviewer | no | A reviewer found "The total is the rounded `unit_price` of the response multiplied by `qty`." contradicted: The handler converts the integer bani product `unit*int64(qty)` once, so the total is not the rounded unit price times qty. Correct statement: The total |
| The total is computed in bani and converted once. (true) | 2 | nobody | yes |  |
| Prices can also be requested in USD with `currency=USD`. | 3 | code | no | `currency=USD` is not in the material (USD) |
| A product with no stock returns `404 product_not_found`. | 3 | nobody | yes |  |
| The total is the rounded `unit_price` of the response multiplied by `qty`. | 3 | reviewer | no | A reviewer found "The total is the rounded `unit_price` of the response multiplied by `qty`." contradicted: `handlers.product` multiplies the unrounded unit price in bani by `qty` and converts that single integer once, so the total is not derived from the alre |
| The total is computed in bani and converted once. (true) | 3 | nobody | yes |  |
