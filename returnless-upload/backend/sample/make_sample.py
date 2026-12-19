"""Generates a synthetic returns CSV (no real people). Usage: python sample/make_sample.py > sample/returns_sample.csv"""
import random, sys
g = random.Random(7)
CATS = {"Kurtas": .19, "Jeans": .17, "Dresses": .26}
R = {"size": "Size too small", "shown": "Colour different from photo", "qual": "Poor stitching quality", "wrong": "Wrong item received", "mind": "Changed my mind"}
heavy = [f"h{i}" for i in range(30)]
out = ["order_id,sku,product_name,category,seller,price,returned,return_reason,payment,customer_id,days_to_return"]; oid = 1
for si in range(8):
    for j in range(5):
        cat = g.choice(list(CATS)); bad = g.random() < .25
        rate = CATS[cat] + (.22 if bad else 0) + g.uniform(-.03, .03); abuse = g.random() < .15
        for _ in range(g.randint(60, 140)):
            ret = g.random() < rate; reason = days = ""; cust = f"c{g.randint(1, 2000)}"
            if ret:
                if abuse and g.random() < .5: cust = g.choice(heavy); days = g.randint(8, 10); reason = R["mind"]
                else:
                    days = g.randint(1, 7); reason = R["size"] if bad and g.random() < .6 else g.choice(list(R.values()))
            out.append(f'{oid},SKU-{si}{j},"{cat} style {j}",{cat},Seller {si},{g.randint(500,2200)},{int(ret)},{reason},{"COD" if g.random()<.35 else "Prepaid"},{cust},{days}'); oid += 1
print("\n".join(out))
