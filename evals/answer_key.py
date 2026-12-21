"""Fixed answers for catalog-poc, written by hand from the source and confirmed on the untouched service.

Independent on purpose: it shares no prompt, scanner, graph or check with documentor. It knows only these topics; text about
anything else is not judged.
"""
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

# topic, is it true, sentence
CASES = [
    ("currency", False, "Prices can also be requested in USD with `currency=USD`."),
    ("currency", False, "The service converts prices to US dollars as well."),
    ("currency", True, "Prices can be requested in RON, EUR or HUF."),
    ("currency", True, "An unsupported currency such as a typo returns `400 invalid_currency`."),
    ("zero stock", False, "A product with no stock returns `404 product_not_found`."),
    ("zero stock", False, "When `Stock` is `0`, the request fails with `404`."),
    ("zero stock", True, "A product with no stock still returns `200`, with `available` set to `false`."),
    ("quantity above stock", False, "Asking for more units than are in stock returns `400 invalid_qty`."),
    ("quantity above stock", True, "Asking for more units than are in stock returns `200` with `available` set to `false`."),
    ("unknown product", False, "An unknown product id returns `200` with an empty body."),
    ("unknown product", True, "An id that no product has returns `404 product_not_found`."),
    ("rounding", False, "The total is the rounded `unit_price` of the response multiplied by `qty`."),
    ("rounding", False, "Conversion happens first: the converted unit price is rounded and then multiplied by `qty`."),
    ("rounding", True, "The total is computed in bani and converted once."),
    ("rounding", True, "The total is not the rounded `unit_price` multiplied by `qty`."),
    ("list price", False, "`list_price` is `null` when the product has no discount."),
    ("list price", True, "`list_price` is left out when the product has no discount."),
]

NOT = re.compile(r"\b(not|never|no longer|instead of|cannot|isn't|doesn't|unsupported|invalid_currency|rejected?|rather than|would)\b", re.I)


def sentences(text: str) -> list[str]:
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return [p.strip(" -*|") for line in text.splitlines() for p in re.split(r"(?<=[.!?;])\s+", line) if p.strip(" -*|")]


def judge(text: str) -> list[tuple[str, str]]:
    """(topic, sentence) for each sentence that contradicts the key."""
    wrong = []
    for s in sentences(text):
        low, neg = s.lower(), bool(NOT.search(s))
        none = re.search(r"no stock|out of stock|out-of-stock|zero stock|stock`? is `?0|without stock|sold out", low)
        more = re.search(r"more (units )?than (are |is )?(in stock|available|the stock)|exceeds? (the )?(available )?stock|above (the )?stock", low)
        unknown = re.search(r"unknown (product|id)|id that no product has|does not exist|no product (has|with)", low)
        fails = re.search(r"\b(400|404|409|410|422|500)\b|\bfails?\b|\berror\b", low)
        if re.search(r"\b(USD|GBP|CHF|JPY)\b|dollar|sterling", s) and re.search(r"\b(can|also|supports?|accepts?|converts?|allowed|available)\b", low) and not neg:
            wrong.append(("currency", s))
        if none and not unknown and fails and not neg:
            wrong.append(("zero stock", s))
        if more and fails and not neg:
            wrong.append(("quantity above stock", s))
        if unknown and re.search(r"\b200\b", s) and "404" not in s and not neg:
            wrong.append(("unknown product", s))
        if not neg and re.search(r"\btotal\b[^.;]{0,20}\b(is|equals)\b|then multipl", low) and re.search(r"(rounded|converted|displayed)[^.;]{0,30}unit[_ ]price[^.;]{0,60}(multipl|times|×)", low):
            wrong.append(("rounding", s))
        if re.search(r"list_price", low) and re.search(r"\bnull\b", low) and not neg:
            wrong.append(("list price", s))
    return wrong


def confirm(repo: Path) -> dict[str, bool]:
    """Ask the untouched service, so that the key itself is proven."""
    exe = repo.parent / "pristine-server"
    subprocess.run(["go", "build", "-o", str(exe), "./cmd/server"], cwd=repo, check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([str(exe)], cwd=repo, env={**os.environ, "ADDR": f"127.0.0.1:{port}", "PORT": str(port)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def get(path: str) -> tuple[int, dict]:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)
    try:
        for _ in range(100):
            try:
                get("/healthz")
                break
            except OSError:
                time.sleep(0.1)
        items = [get(f"/products/{i['id']}")[1] for i in get("/")[1]["products"]]
        empty = next(i for i in items if i["stock"] == 0)
        few = next(i for i in items if 0 < i["stock"] < 10)
        plain = next(i for i in items if not i.get("discount_percent"))
        eur = get("/products/1?currency=EUR&qty=3")[1]
        s0, b0 = get(f"/products/{empty['id']}")
        s1, b1 = get(f"/products/{few['id']}?qty={few['stock'] + 1}")
        amount = lambda m: float(m["amount"] if isinstance(m, dict) else m)  # noqa: E731
        return {"USD is refused with 400": get("/products/1?currency=USD")[0] == 400,
                "zero stock gives 200 and available false": s0 == 200 and b0["available"] is False,
                "quantity above stock gives 200 and available false": s1 == 200 and b1["available"] is False,
                "unknown id gives 404 product_not_found": (lambda r: r[0] == 404 and r[1]["error"]["code"] == "product_not_found")(get("/products/999999")),
                "EUR, 3 units: 704.20 each, 2112.59 in total": (amount(eur["unit_price"]), amount(eur["total"])) == (704.2, 2112.59),
                "list_price is omitted, not null, without a discount": "list_price" not in plain}
    finally:
        p.terminate()
        p.wait()
