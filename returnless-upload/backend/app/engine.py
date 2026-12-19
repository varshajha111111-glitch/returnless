"""Deterministic rules engine: CSV -> per-product aggregates -> findings.
Everything the AI agents say is grounded in numbers computed here.
Customer IDs are used only in memory to count patterns and are never stored."""
import csv, io, re
from collections import defaultdict

FIELDS = ["sku", "ret", "name", "cat", "seller", "price", "reason", "pay", "cust", "days"]
REQUIRED = ["sku", "ret"]
ALIASES = {
    "sku": ["sku", "productid", "itemid", "itemcode", "productcode", "articlecode", "article", "styleid", "id"],
    "name": ["productname", "name", "title", "itemname"],
    "cat": ["category", "cat", "categoryname", "productcategory", "segment", "vertical"],
    "seller": ["seller", "sellername", "vendor", "brand", "merchant"],
    "price": ["price", "sellingprice", "mrp", "amount", "itemprice"],
    "ret": ["returned", "isreturned", "returnflag", "return", "status", "orderstatus", "orderstate", "state"],
    "reason": ["returnreason", "reason", "whyback", "returnremark", "reasoncode"],
    "pay": ["payment", "paymentmode", "paymentmethod", "paymenttype"],
    "cust": ["customerid", "customer", "userid", "buyerid"],
    "days": ["daystoreturn", "returndays", "daysbeforereturn"],
}
REASONS = ["size", "shown", "qual", "wrong", "mind"]
REASON_LABEL = {"size": "Size / fit", "shown": "Not as shown", "qual": "Quality", "wrong": "Wrong item",
                "mind": "Changed mind / other", "abuse": "Abuse signal"}
LATE_DAY = 8          # returns on/after this day of a ~10-day window count as "late"
REPEAT_RETURNS = 4    # a customer with this many returns in the file is a "repeat returner"
MIN_ORDERS = 20


def _norm(h): return re.sub(r"[^a-z0-9]", "", h.lower())
def is_pii(v): return bool(re.search(r"[^\s@]+@[^\s@]+\.[a-z]{2,}", v, re.I) or re.search(r"(^|\D)(\+?91[\s-]?)?[6-9]\d{9}(\D|$)", v))
def rupee_cost(price): return 250 + 0.12 * price
def guess_returned(v): return bool(re.search(r"^(1|true|yes|y)$|return|rto|refund", v, re.I))
def classify_reason(t):
    t = (t or "").lower()
    if re.search(r"size|fit|small|large|tight|loose|short|long", t): return "size"
    if re.search(r"colou?r|image|photo|not as|shown|describ|different from", t): return "shown"
    if re.search(r"quality|defect|damag|torn|fabric|stitch|faulty", t): return "qual"
    if re.search(r"wrong|incorrect", t): return "wrong"
    return "mind"


def read_csv(text):
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2: raise ValueError("The file has no data rows.")
    return rows[0], rows[1:]


def auto_map(header, rows):
    """Guess field -> column index (-1 if none). Columns holding personal data are locked out."""
    hn = [_norm(h) for h in header]
    mapping = {f: next((i for i, h in enumerate(hn) if h in ALIASES[f]), -1) for f in FIELDS}
    # 'ret' aliases include status names; prefer an explicit returned flag if both exist
    for pref in ("returned", "isreturned", "returnflag"):
        if pref in hn: mapping["ret"] = hn.index(pref); break
    pii = set()
    for i, _ in enumerate(header):
        if i in (mapping["sku"], mapping["price"], mapping["days"]): continue
        if any(is_pii(r[i]) for r in rows[:300] if i < len(r)): pii.add(i)
    for f in FIELDS:
        if mapping[f] in pii: mapping[f] = -1
    return mapping, pii


def distinct_values(rows, idx, limit=30):
    c = defaultdict(int)
    for r in rows:
        if idx < len(r): c[r[idx].strip().lower()] += 1
    return sorted(c.items(), key=lambda x: -x[1])[:limit]


def aggregate(header, rows, mapping, returned_values, pii=frozenset()):
    notes = []
    m = mapping
    if pii: notes.append("Personal data detected in column(s) " + ", ".join(header[i] for i in sorted(pii)) + "; locked and never read.")
    if m["sku"] < 0 or m["ret"] < 0: raise ValueError("Mapping needs a product ID column and a returned column.")
    rv = {v.strip().lower() for v in returned_values}
    if not rv: raise ValueError("returned_values is empty: say which values mean 'returned'.")
    g = lambda r, f: (r[m[f]].strip() if 0 <= m[f] < len(r) else "")
    is_ret = lambda r: g(r, "ret").lower() in rv
    cust_ret = defaultdict(int)
    if m["cust"] >= 0:
        for r in rows:
            if is_ret(r): cust_ret[g(r, "cust")] += 1
    P = {}
    for r in rows:
        sid = g(r, "sku")
        if not sid: continue
        o = P.setdefault(sid, dict(id=sid, name=g(r, "name") or sid, cat=g(r, "cat") or ("Uncategorised" if m["cat"] >= 0 else "All products"),
                                   seller=g(r, "seller") or ("Unknown seller" if m["seller"] >= 0 else "All sellers"),
                                   pr=0.0, n=0, ret=0, cod=0, sh=dict.fromkeys(REASONS, 0), rep=0, late=0, ab=0, cu=defaultdict(int)))
        o["n"] += 1
        try:
            p = float(g(r, "price"))
            if p > 0: o["pr"] += p
        except ValueError: pass
        if m["pay"] >= 0 and re.search(r"cod|cash", g(r, "pay"), re.I): o["cod"] += 1
        if m["cust"] >= 0: o["cu"][g(r, "cust")] += 1
        if is_ret(r):
            o["ret"] += 1
            o["sh"][classify_reason(g(r, "reason")) if m["reason"] >= 0 else "mind"] += 1
            rep = m["cust"] >= 0 and cust_ret[g(r, "cust")] >= REPEAT_RETURNS
            try: late = m["days"] >= 0 and float(g(r, "days")) >= LATE_DAY
            except ValueError: late = False
            o["rep"] += rep; o["late"] += late; o["ab"] += rep and late
    keep = [o for o in P.values() if o["n"] >= MIN_ORDERS]
    if len(keep) < len(P): notes.append(f"Skipped {len(P)-len(keep)} products with fewer than {MIN_ORDERS} orders (too few to judge).")
    if not keep: raise ValueError("No product has enough orders to analyse.")
    cat = defaultdict(lambda: [0, 0])
    for o in keep: cat[o["cat"]][0] += o["n"]; cat[o["cat"]][1] += o["ret"]
    if m["reason"] < 0: notes.append("No return reason column: all returns appear as 'Changed mind / other'.")
    if m["cust"] < 0 or m["days"] < 0: notes.append("Abuse signals need customer_id and days_to_return: none computed.")
    if m["cat"] < 0: notes.append("No category column: one benchmark for all products.")
    if m["seller"] < 0: notes.append("No seller column: seller view is a single bar.")
    if m["price"] < 0: notes.append("No price column: cost uses a flat Rs 250 per return.")
    out = []
    for o in keep:
        rt = max(1, o["ret"]); ab = min(0.6, o["ab"] / rt)
        sh = {k: v / rt * (1 - ab) for k, v in o["sh"].items()}; sh["abuse"] = ab
        cs = list(o["cu"].values()); br = (sum(1 for x in cs if x > 1) / len(cs)) if cs else 0
        price = round(o["pr"] / o["n"]) if o["pr"] else 0
        bench = max(0.03, cat[o["cat"]][1] / cat[o["cat"]][0])
        s = dict(id=o["id"], name=o["name"], cat=o["cat"], seller=o["seller"], price=price, orders=o["n"], returns=o["ret"],
                 rate=o["ret"] / o["n"], bench=bench, sh=sh, cod=o["cod"] / o["n"], brk=br, rep=o["rep"] / rt, late=o["late"] / rt)
        s["cost"] = s["returns"] * rupee_cost(price)
        s["excess"] = max(0, (s["rate"] - bench) * s["orders"]) * rupee_cost(price)
        out.append(s)
    return out, notes


def summarize(skus, top=6):
    orders = sum(s["orders"] for s in skus); returns = sum(s["returns"] for s in skus)
    excess = sum(s["excess"] for s in skus)
    fixable = sum(s["excess"] * (s["sh"]["size"] + s["sh"]["shown"] + s["sh"]["qual"]) for s in skus)
    mix = {k: sum(s["returns"] * s["sh"][k] for s in skus) / max(1, returns) for k in REASONS + ["abuse"]}
    sellers = defaultdict(lambda: dict(excess=0.0, orders=0, returns=0))
    for s in skus:
        x = sellers[s["seller"]]; x["excess"] += s["excess"]; x["orders"] += s["orders"]; x["returns"] += s["returns"]
    sl = sorted(({"seller": k, **v} for k, v in sellers.items()), key=lambda x: -x["excess"])[:7]
    cases = sorted(skus, key=lambda s: -s["excess"])[:top]
    return dict(orders=orders, returns=returns, return_rate=returns / max(1, orders), cost_inr=sum(s["cost"] for s in skus),
                excess_cost_inr=excess, fixable_share=min(0.92, fixable / max(1, excess)), reason_mix=mix, top_sellers=sl,
                cases=[dict(sku=c["id"], name=c["name"], seller=c["seller"], category=c["cat"], return_rate=c["rate"],
                            benchmark=c["bench"], excess_cost_inr=c["excess"]) for c in cases])


# ---- checkout return-risk model (illustrative, hand-set weights; replace with a trained model in a pilot) ----
import math
CAT_BASE = {"Kurtas": .19, "Jeans": .17, "Dresses": .26, "Sneakers": .15, "T-shirts": .14, "Ethnic sets": .24}
def risk_score(category, size_gap, size_chart_accuracy, customer_return_rate_90d, bracketing, cod):
    b = CAT_BASE.get(category, .2)
    f = [("Category baseline", math.log(b / (1 - b))), ("Size mismatch", .5 * abs(size_gap)),
         ("Inaccurate size chart", (100 - size_chart_accuracy) / 100 * 1.8), ("Customer history", customer_return_rate_90d * 1.6),
         ("Bracketing sizes", .9 if bracketing else 0), ("Cash on delivery", .55 if cod else 0)]
    p = 1 / (1 + math.exp(-sum(v for _, v in f)))
    drivers = sorted(({"driver": k, "weight": round(v, 2)} for k, v in f[1:]), key=lambda x: -x["weight"])
    if p < .3: action = "Low risk: add no friction."
    elif size_gap and size_chart_accuracy < 85: action = "Show a fit nudge and keep free exchange. Do not block the order."
    elif bracketing: action = "Offer size-help chat and free exchange instead of buying several sizes."
    elif cod: action = "Offer a small prepaid discount. Cash on delivery stays available."
    else: action = "Show size guidance and clearer photos before checkout."
    return dict(probability=round(p, 3), drivers=drivers, suggested_action=action,
                fairness="Pincode, name, gender and other personal attributes are not accepted or used.")


def impact(orders, aov, return_rate, cost_per_return, reduction):
    def save(k): return orders * return_rate * reduction * k * cost_per_return
    p1, p2 = return_rate, return_rate * (1 - reduction)
    n = math.ceil(16 * ((p1 * (1 - p1) + p2 * (1 - p2)) / 2) / (p1 - p2) ** 2) if p1 != p2 else None
    return dict(returns_avoided=round(orders * return_rate * reduction), savings_inr=dict(cautious=save(.5), base=save(1), strong=save(1.5)),
                gain_share_10pct_inr=save(1) * .1, holdout_orders_per_arm=n,
                note="Assumptions to validate in a pilot with a control group; not a guarantee.")
