"""Разовый прогон: отбор Merkl после правок (файл временный)."""
import sys
sys.path.insert(0, ".")
from src import merkl
from src.data import portfolio_snapshot

df, total, stamp, err = portfolio_snapshot()
hold = merkl.holdings_by_class(df.to_dict("records"))
print("мои размеры:", {k: round(v) for k, v in sorted(hold.items(), key=lambda x: -x[1])})
opps = merkl.fetch_live()
print("кампаний живых:", len(opps))
counts = merkl.by_asset(opps, min_tvl=100_000.0)
print("\nкампаний по моим активам (TVL>=100k, EVM):")
for cls, usd in sorted(hold.items(), key=lambda x: -x[1]):
    print(f"  {cls:<6} держу ${usd:7.0f} -> кампаний {counts.get(cls,0)}")
for floor in (100_000.0, 25_000.0):
    print(f"\n=== можно взять СЕЙЧАС (TVL>=${floor/1e3:.0f}к) ===")
    rows = merkl.select(opps, hold, amount=250.0, min_tvl=floor, affordable_only=True, limit=12)
    if not rows: print("  пусто")
    for r in rows:
        print(f"  {r['need']:<16} {r['chain'][:12]:<13} {r['protocol'][:12]:<13} {r['what'][:20]:<21} APR{r['apr']:7.2f}% TVL${r['tvl']/1e3:7.0f}к платят {r['pays'][:18]:<19} мой ${r['mine_usd']:7.2f} -> ${r['per_year']:6.2f}/год")
print("\n=== чего у меня нет (топ-6) ===")
rows = merkl.select(opps, hold, amount=250.0, min_tvl=100_000.0, limit=400)
for r in [x for x in rows if x["mine_usd"] <= 0][:6]:
    print(f"  {r['need']:<16} {r['chain'][:12]:<13} {r['protocol'][:12]:<13} {r['what'][:20]:<21} APR{r['apr']:7.2f}% TVL${r['tvl']/1e3:7.0f}к -> ${r['per_year']:6.2f}/год {r['missing']}")
