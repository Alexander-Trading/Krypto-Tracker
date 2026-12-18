"""Regressionstests für die Korrekturen vom 18.12.2026 (synthetische Daten)."""
import asyncio
import csv
import io
import sqlite3
import sys
import tempfile
from decimal import Decimal as D
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py"))
import ledger as L
import tax as T
import checks as C
import statements as S
import okx_import as I
import webapi as W
import market as M


def db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    L.init_db(c)
    return c


def tx(c, ts, typ, acc, bucket, entries, ext):
    return L.add_transaction(c, L.Transaction(
        ts_utc=ts, tx_type=typ, account=acc, tax_bucket=bucket,
        source="test", external_id=ext, entries=[L.Entry(*e) for e in entries]))


async def fx(a, d):
    return D("0.9") if a in ("USDC", "USDT") else D("1000")


def trade_row(i, action, price, qty, fee="-1"):
    return {"id": str(i), "Time": f"2025-01-0{i} 10:00:00", "Trade Type": "Futures",
            "Action": action, "Symbol": "BTC-USDC-SWAP", "Amount": str(qty),
            "Filled Price": str(price), "Trading Unit": "0.01 BTC", "Position Change": "0",
            "Position Balance": "0", "PnL": "0", "Fee": fee, "Fee Unit": "USDC",
            "Balance Unit": "USDC", "Balance Change": fee, "Balance": "100", "Order id": str(i)}


def csv_text(rows):
    f = io.StringIO()
    f.write("UID:1,Time Zone:UTC+0\n")
    writer = csv.DictWriter(f, fieldnames=rows[0])
    writer.writeheader()
    writer.writerows(rows)
    return f.getvalue()


async def main():
    for limit in (600, 1000, 256):
        assert T.apply_freigrenze(D(limit)-D(".01"), D(0), D(limit))["taxable"] == 0
        assert T.apply_freigrenze(D(limit), D(0), D(limit))["taxable"] == D(limit)
        assert T.apply_freigrenze(D(limit), D(100), D(limit))["taxable"] == D(limit)-100
    print("OK: Freigrenzen")

    meta = {"tz_offset": timedelta(0)}
    a, b, d = trade_row(1, "Buy", 100, 10, "0"), trade_row(2, "Sell", 120, 5), trade_row(3, "Sell", 130, 5)
    p = I.derive_positions([b, a], meta)[0]
    assert p["avg_entry"] == 100 and p["contracts"] == 5
    short = I.derive_positions([trade_row(1, "Sell", 120, 10), trade_row(2, "Buy", 100, 5)], meta)[0]
    assert short["avg_entry"] == 120 and short["contracts"] == -5
    reversal = I.derive_positions([a, trade_row(2, "Sell", 120, 15)], meta)[0]
    assert reversal["avg_entry"] == 120 and reversal["contracts"] == -5
    increase = I.derive_positions([a, trade_row(2, "Buy", 120, 10)], meta)[0]
    assert increase["avg_entry"] == 110 and increase["contracts"] == 20
    assert I.derive_positions([a, b, d], meta) == []
    c = db()
    for rows, size in (([a], "10"), ([b], "5")):
        result = await W._route_post("/api/import", {"name": "test.csv", "text": csv_text(rows)}, c)
        assert result["positions"][0]["contracts"] == size
        assert result["positions"][0]["avg_entry"] == "100"
    result = await W._route_post("/api/import", {"name": "test.csv", "text": csv_text([d])}, c)
    assert result["positions"] == [] and W.get_state(c, "positions") == []
    # Reimport idempotent, keine Wiedereröffnung der Position.
    await W._route_post("/api/import", {"name": "test.csv", "text": csv_text([a,b,d])}, c)
    assert W.get_state(c, "positions") == []
    assert c.execute("SELECT COUNT(*) FROM futures_rows").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2
    await W._route_post("/api/reset", {}, c)
    assert c.execute("SELECT COUNT(*) FROM futures_rows").fetchone()[0] == 0
    print("OK: Futures, Teilschließung, Richtungswechsel, Nullbuchung und Import")

    c = db()
    tx(c, "2025-02-01T10:00:00Z", "trade_spot", "trading", "par23", [("BTC","-1"),("EUR","2000")], "missing")
    rep = await T.build_report(c, fx)
    assert rep["blocked"] and rep["warnings"]
    original = M.eur_rate_on
    M.eur_rate_on = fx
    try:
        for fmt in ("csv","pdf"):
            resp = await W._route_get("/api/tax", "format="+fmt, c)
            assert "__error__" in resp
    finally:
        M.eur_rate_on = original
    print("OK: Export-Sperre bei fehlendem FIFO-Lot")

    c = db()
    tx(c,"2025-01-01T10:00:00Z","trade_spot","trading","par23",[("EUR","-1000"),("BTC","1")],"buy")
    wd = tx(c,"2025-02-01T10:00:00Z","withdrawal","trading","neutral",[("BTC","-0.8"),("BTC","-0.01","fee")],"wd")
    C.set_flow_mode(c,wd,"carry")
    d,o,w,n = T.build_lots(c,{("BTC","2025-02-01"):D(2000)})
    assert L.balances(c)["BTC"] == sum(l["qty"] for l in o) == D(".99")
    assert len(d)==1 and d[0]["kind"]=="fee" and d[0]["gain_eur"]==D(10)
    assert not w
    print("OK: Transfergebühren")

    c = db()
    tx(c,"2021-01-01T10:00:00Z","trade_spot","trading","par23",[("EUR","-1000"),("BTC","1")],"buy")
    tx(c,"2025-03-01T10:00:00Z","trade_spot","trading","par23",[("BTC","-1"),("EUR","2500")],"sell")
    tx(c,"2026-01-01T10:00:00Z","trade_derivative","trading","par20",[("EUR","200","pnl")],"future")
    report = await S.origin_report(c,fx,"2025-12-31")
    assert [y["year"] for y in report["years"]] == [2021,2025]
    assert D(report["years"][-1]["par23Free"]) == 1500 and D(report["realized"]) == 1500
    before = await S.origin_report(c,fx,"2020-12-31")
    assert before["years"] == [] and D(before["realized"]) == 0
    print("OK: Stichtag und steuerfreie Gewinne im Herkunftsnachweis")

    c = db()
    tx(c,"2025-12-31T22:59:59Z","deposit","funding","neutral",[("EUR","10")],"old")
    tx(c,"2025-12-31T23:00:00Z","deposit","funding","neutral",[("EUR","1000")],"new")
    assert T.utc_cutoff("2025-12-31") == "2025-12-31T23:00:00Z"
    assert T.utc_cutoff("2025-06-30") == "2025-06-30T22:00:00Z"
    assert T.utc_cutoff("2025-03-30") == "2025-03-30T22:00:00Z"
    assert T.utc_cutoff("2025-10-26") == "2025-10-26T23:00:00Z"
    assert D((await S.holdings_at(c,"2025-12-31",fx))["totalValue"]) == 10
    print("OK: Stichtagsgrenzen MEZ/MESZ")

    c = db()
    tx(c,"2025-01-01T10:00:00Z","deposit","funding","neutral",[("USDC","1000")],"external")
    p = await T.portfolio(c,[],fx)
    assert D(p["totalEur"]) == D(p["depositedEur"]) == 900 and D(p["resultEur"]) == 0
    print("OK: historische Krypto-Einzahlungen")

    c = db()
    T.set_loss_carryforward(c,2025,"par23",D(300))
    tx(c,"2026-01-01T10:00:00Z","trade_spot","trading","par23",[("EUR","-1000"),("BTC","1")],"buy")
    tx(c,"2026-02-01T10:00:00Z","trade_spot","trading","par23",[("BTC","-1"),("EUR","2500")],"sell")
    tx(c,"2026-02-01T10:00:00Z","trade_derivative","trading","par20",[("EUR","800","pnl")],"pnl")
    T.set_sparerpauschbetrag(c,2026,D(200))
    report = await T.build_report(c,fx)
    y = report["years"][-1]
    assert D(y["par23"]["lossCarryIn"]) == 300 and D(y["par23"]["taxable"]) == 1200
    assert D(y["par20"]["taxable"]) == 600
    T.set_sparerpauschbetrag(c,2026,None)
    assert D((await T.build_report(c,fx))["years"][-1]["par20"]["taxable"]) == 0
    print("OK: Verlustvortrag in leerem Jahr und Sparer-Pauschbetrag")

    c = db()
    header = "Datum,Asset,Menge,EUR-Kosten,Herkunft\n"
    good = header+"2024-01-01,BTC,1,1000,Test\n2024-01-01,ETH,2,2000,Test\n"
    I.import_wallet_lots(c, good)
    result = I.import_wallet_lots(c,good.replace("ETH,2","ETH,falsch"))
    assert result["imported"] == 0 and result["problems"]
    assert L.balances(c) == {"BTC": D(1), "ETH": D(2)}
    print("OK: Fehlerhafte Bestandsdatei überschreibt keine Daten")

    with tempfile.TemporaryDirectory() as td:
        old = Path(td)/"old.db"
        con = sqlite3.connect(old)
        con.row_factory = sqlite3.Row
        L.init_db(con)
        con.execute("DROP TABLE futures_rows")
        con.commit()
        con.close()
        assert L.inspect_db_file(old)["ok"]  # alte Sicherung bleibt kompatibel
        con = sqlite3.connect(old)
        con.row_factory = sqlite3.Row
        L.init_db(con)
        assert con.execute("SELECT COUNT(*) FROM futures_rows").fetchone()[0] == 0
        con.close()
        junk = Path(td)/"junk.db"
        con = sqlite3.connect(junk)
        con.executescript("CREATE TABLE transactions(id,ts_utc); CREATE TABLE entries(id);")
        con.close()
        assert not L.inspect_db_file(junk)["ok"]
    print("OK: Datenbankprüfung und Migration alter Sicherung")

    # Native PDF Smoke-Test, sofern ReportLab installiert ist.
    try:
        import pdf_report as P
    except ImportError:
        print("PDF-Smoke-Test übersprungen (ReportLab nicht installiert)")
    else:
        normal = await T.build_report(c, fx)
        hold = await S.holdings_at(c,"2025-12-31",fx)
        origin = await S.origin_report(c,fx,"2025-12-31")
        for pdf in (P.build_pdf(normal,2024,"Test"), P.build_holdings_pdf(hold),
                    P.build_origin_pdf(origin)):
            assert pdf.startswith(b"%PDF-") and len(pdf) > 1000
        c = db()
        tx(c,"2025-02-01T10:00:00Z","trade_spot","trading","par23",[("BTC","-1"),("EUR","2000")],"missing")
        bad = await T.build_report(c,fx)
        assert P.build_pdf(bad,2025,"Test").startswith(b"%PDF-")
        assert P.build_holdings_pdf(await S.holdings_at(c,"2025-12-31",fx)).startswith(b"%PDF-")
        print("OK: PDF-Erstellung inkl. Warnungen")
    print("ALLE REGRESSIONSTESTS OK")


if __name__ == "__main__":
    asyncio.run(main())
