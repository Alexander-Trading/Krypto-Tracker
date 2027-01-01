"""Calendar rollover and loss carryforward, no real data or network."""
import asyncio
from test_regressions import db, tx, fx, D, L, T, W, M

async def main():
    c=db()
    old_now=L.now_utc
    old_fetch=M.eur_rate_on
    M.eur_rate_on=fx
    try:
        # German midnight is 23 UTC on 31 December.
        L.now_utc=lambda:"2026-12-31T22:59:59Z"
        rep=await W._route_get("/api/tax","",c)
        assert [y["year"] for y in rep["years"]]==[2026]
        assert rep["currentYear"]==2026
        tx(c,"2026-12-01T10:00:00Z","trade_derivative","trading","par20",[("EUR","-250","pnl")],"loss")
        L.now_utc=lambda:"2026-12-31T23:00:00Z"
        rep=await W._route_get("/api/tax","",c)
        assert [y["year"] for y in rep["years"]]==[2026,2027]
        assert rep["currentYear"]==2027
        new=rep["years"][-1]
        assert new["transactionCount"]==0
        assert D(new["par20"]["result"])==0 and D(new["par20"]["lossCarryIn"])==250
        assert D(new["par20"]["carryOut"])==250
        assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]==1
        rerun=await W._route_post("/api/retry-rates",{},c)
        assert rerun["currentYear"]==2027
        historical=await T.build_report(c,fx,until="2026-12-31",include_current_year=True)
        assert [y["year"] for y in historical["years"]]==[2026]
        L.now_utc=lambda:"2027-12-31T23:00:00Z"
        rep=await W._route_get("/api/tax","",c)
        assert rep["currentYear"]==2028
        assert rep["years"][-1]["year"]==2028 and D(rep["years"][-1]["par20"]["lossCarryIn"])==250
    finally:
        L.now_utc=old_now
        M.eur_rate_on=old_fetch
    print("STEUERJAHR OK: leere DB, Jahreswechsel MEZ, Vortrag, Stichtag, Wiederholung, keine künstlichen Buchungen")

if __name__=="__main__":
    asyncio.run(main())
