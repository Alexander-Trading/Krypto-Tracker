"""Regression cases for 2026-12-26 audit. Synthetic data only."""
import asyncio
from test_regressions import db, tx, fx, trade_row, D, T, C, I, L, M, W, timedelta

async def main():
    c=db()
    tx(c,"2025-01-01T10:00:00Z","deposit","funding","neutral",[("EUR","1000")],"cash")
    tx(c,"2025-01-02T10:00:00Z","transfer","funding","neutral",[("EUR","-1000")],"out")
    tx(c,"2025-01-02T10:00:00Z","transfer","trading","neutral",[("USDC","1100")],"in")
    rep=await T.build_report(c,fx)
    assert rep["blocked"] and any("FIFO" in w for w in rep["warnings"])

    c=db()
    dep=tx(c,"2025-01-01T10:00:00Z","deposit","funding","neutral",[("BTC","1")],"external")
    assert (await T.build_report(c,fx))["blocked"]
    C.set_flow_mode(c,dep,"external_cost","2023-01-01","1500")
    rep=await T.build_report(c,fx)
    assert not rep["blocked"] and rep["openLots"][0]["acquired"]=="2023-01-01"
    assert D(rep["openLots"][0]["cost_eur"])==1500
    tx(c,"2025-02-01T10:00:00Z","trade_spot","trading","par23",[("BTC","-1"),("EUR","3000")],"sale")
    rep=await T.build_report(c,fx)
    assert not rep["blocked"] and not rep["years"][-1]["par23"]["disposals"][0]["taxable"]
    C.set_flow_mode(c,dep,"external")
    assert (await T.build_report(c,fx))["years"][-1]["par23"]["disposals"][0]["taxable"]
    assert C.flows(c)[0]["confirmed"]

    c=db(); meta={"tz_offset":timedelta(0)}
    def leg(i,asset,amt):
        r=trade_row(i,"Buy",1000,1,"0")
        r.update({"Time":"2025-01-01 10:00:00","Trade Type":"Spot","Order id":"A","Balance Unit":asset,"Balance Change":str(amt),"Symbol":"BTC-EUR"})
        return r
    a,b,d,e=leg(1,"BTC",1),leg(2,"EUR",-1000),leg(3,"BTC",1),leg(4,"EUR",-1200)
    I.import_trading(c,[a,b],meta,"okx_csv")
    I.import_trading(c,[a,b,d,e],meta,"okx_csv")
    I.import_trading(c,[d,e],meta,"okx_csv")
    rep=await T.build_report(c,fx)
    assert L.balances(c)=={"BTC":D(2),"EUR":D(-2200)}
    assert len(rep["openLots"])==1 and D(rep["openLots"][0]["cost_eur"])==2200
    assert not rep["blocked"]
    c=db()
    I.import_trading(c,[a],meta,"okx_csv")
    assert (await T.build_report(c,fx))["blocked"]
    I.import_trading(c,[b],meta,"okx_csv")
    assert not (await T.build_report(c,fx))["blocked"]

    a=trade_row(1,"Buy",100,10,"0"); a["Position Change"]="100"
    f=trade_row(2,"Funding fee",0,10,"0"); f["PnL"]="-10"
    b=trade_row(3,"Sell",100,10,"0"); b["Position Change"]="-90"
    d=trade_row(4,"Buy",100,10,"0"); d["Position Change"]="100"; d["Position Balance"]="100"
    p=I.derive_positions([a,f,b,d],meta)[0]
    assert p["margin_balance"]==100 and p["funding"]==0 and p["cycleStart"].endswith("#4")

    old=M._get
    async def wrong(path,**kwargs):
        assert kwargs["bar"]=="1Dutc"
        return [["1609459200000","1","1","1","123","0","0","0","1"]]
    async def correct(path,**kwargs):
        assert kwargs["bar"]=="1Dutc"
        return [["1735689600000","1","1","1","123","0","0","0","1"]]
    M._get=wrong
    try:
        assert await M._close_on("BTC-EUR","2025-01-01") is None
        M._get=correct
        assert await M._close_on("BTC-EUR","2025-01-01")==123
    finally: M._get=old
    calls=[]
    async def batch(path,**kwargs):
        calls.append(kwargs)
        return [["1735776000000","1","1","1","200","0","0","0","1"],
                ["1735689600000","1","1","1","100","0","0","0","1"]]
    M._get=batch
    try:
        assert await M._close_on("DEMO-EUR","2025-01-02")==200
        assert await M._close_on("DEMO-EUR","2025-01-01")==100
        assert len(calls)==1 and calls[0]["limit"]=="100"
    finally: M._get=old
    c=db()
    T.store_miss(c,"BTC","2025-01-01")
    assert T.recent_miss(c,"BTC","2025-01-01")
    T.store_rate(c,"ETH","2025-01-01",D(123),"okx-utc-v2")
    old=M.eur_rate_on
    M.eur_rate_on=fx
    try:
        await W._route_post("/api/retry-rates",{},c)
        assert not T.recent_miss(c,"BTC","2025-01-01")
        assert T.cached_rate(c,"ETH","2025-01-01")==123
    finally: M.eur_rate_on=old
    c=db(); T.store_rate(c,"BTC","2025-01-01",D(999),"okx")
    assert T.cached_rate(c,"BTC","2025-01-01") is None
    T.store_rate(c,"BTC","2025-01-01",D(123),"okx-utc-v2")
    assert T.cached_rate(c,"BTC","2025-01-01")==123

    c=db(); initial="Datum,Asset,Menge,EUR-Kosten\n2024-01-01,BTC,1,1000\n2024-01-01,ETH,1,1000\n"
    I.import_wallet_lots(c,initial)
    tx(c,"2025-03-01T10:00:00Z","trade_spot","wallet","par23",[("BTC","-1"),("EUR","2500")],"sale")
    outcome=I.import_wallet_lots(c,"Datum,Asset,Menge,EUR-Kosten\n2024-01-01,ETH,1,1000\n")
    assert outcome["imported"]==0 and not (await T.build_report(c,fx))["blocked"]
    assert I.import_wallet_lots(c,initial)["imported"]==2

    c=db()
    tx(c,"2025-01-02T10:00:00Z","trade_spot","trading","par23",[("EUR","-1000"),("BTC","1"),("EUR","10","fee")],"buyrebate")
    tx(c,"2025-02-01T10:00:00Z","trade_spot","trading","par23",[("BTC","-1"),("EUR","2500")],"sale")
    r=await T.build_report(c,fx)
    assert D(r["years"][0]["par23"]["disposals"][0]["cost_eur"])==990
    assert D(r["years"][0]["par23"]["gain"])==1510
    print("AUDIT TESTS OK: Kursdatum/Cache, Import, FIFO-Abgleich, Kaufdaten, Historie, Funding und Rückvergütung")

if __name__=="__main__":
    asyncio.run(main())
