"""
OKX-CSV-Importer
================

Liest die beiden Exporte aus dem Order Center:

  * Funding History  - Ein-/Auszahlungen und Umbuchungen des Funding-Kontos
  * Trading History  - Handel, Gebuehren, Funding-Raten des Trading-Kontos

Beide Dateien tragen in der ersten Zeile ihre Zeitzone. Die wird ausgelesen
und alles nach UTC umgerechnet - nicht darauf verlassen, dass beim Export
UTC eingestellt war.

Buchungslogik
-------------
Margin ist kein Abgang. Wenn du eine Futures-Position eroeffnest, wandert
Guthaben in die Positionsmargin, gehoert dir aber weiter. Gebucht wird
deshalb nur, was den Bestand wirklich veraendert: Gebuehren und Funding.
Wie viel gerade in Margin gebunden ist, merken wir uns getrennt.
"""

import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import ledger as L

# Kontraktgroesse als Rueckfallwert, nur falls "Trading Unit" fehlt oder nicht
# lesbar ist. Der echte Wert kommt normalerweise direkt aus der CSV selbst -
# siehe _parse_trading_unit() - oder aus dem instruments-Endpunkt (market.py).
DEFAULT_CT_VAL = Decimal("0.0001")


def _parse_trading_unit(unit_str):
    """Die Spalte 'Trading Unit' im echten OKX-Export sagt direkt, was ein
    Kontrakt wert ist - z.B. '0.001 ETH' bedeutet: 1 Kontrakt = 0.001 ETH.
    Nur nutzbar, wenn dort wirklich eine Zahl vor dem Kuerzel steht. Steht
    dort nur das Kuerzel ohne Zahl (z.B. einfach 'BTC'), ist NICHT gesagt,
    dass Amount schon direkt in der Basiswaehrung ist - das war ein Fehlschluss
    und hat BTC falsch angezeigt. In dem Fall lieber None zurueckgeben und
    auf den bekannten Schaetzwert zurueckfallen, statt zu raten."""
    if not unit_str:
        return None
    m = re.match(r"^\s*([\d.]+)\s*[A-Za-z]", unit_str.strip())
    if m:
        try:
            return Decimal(m.group(1))
        except Exception:
            return None
    return None  # nur ein Kuerzel, keine Zahl davor -> auf Schaetzwert zurueckfallen


class ImportError_(Exception):
    pass


# --- Kopfzeile -------------------------------------------------------------

def parse_meta(first_line):
    """Liest 'UID:XX,Account Type:Main,Time Zone:UTC+8' aus."""
    meta = {}
    for part in first_line.lstrip("\ufeff").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            meta[k.strip()] = v.strip()

    offset = timedelta(0)
    tz_raw = next((v for k, v in meta.items()
                   if "time zone" in k.lower() or "zeitzone" in k.lower()), "")
    m = re.search(r"(?:UTC|GMT)\s*([+-]?\d+)", tz_raw, re.I)
    if m:
        offset = timedelta(hours=int(m.group(1)))
    return {"raw": meta, "tz_label": tz_raw or "unbekannt",
            "tz_offset": offset, "tz_found": bool(m)}


def to_utc(time_str, offset):
    """'2026-08-18 16:00:02' plus Zeitzonenversatz -> ISO-UTC."""
    naive = datetime.strptime(time_str.strip(), "%Y-%m-%d %H:%M:%S")
    return (naive - offset).replace(tzinfo=timezone.utc) \
        .isoformat(timespec="seconds").replace("+00:00", "Z")


def read_okx_csv(path):
    """Gibt (meta, rows) zurueck. Zeile 1 ist die Kopfzeile mit den Metadaten,
    Zeile 2 sind die Spaltennamen."""
    text = Path(path).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if len(lines) < 2:
        raise ImportError_("Die Datei hat weniger als zwei Zeilen.")

    meta = parse_meta(lines[0])

    # Manche Exporte schieben eine Leerzeile zwischen Kopfzeile und
    # Spaltennamen. Die wuerde sonst als Spaltenzeile gelesen.
    rest = lines[1:]
    while rest and not rest[0].strip():
        rest = rest[1:]
    if not rest:
        return meta, []

    rows = list(csv.DictReader(io.StringIO("\n".join(rest))))

    def has_content(row):
        for v in row.values():
            if isinstance(v, list):
                if any((x or "").strip() for x in v):
                    return True
            elif (v or "").strip():
                return True
        return False

    return meta, [r for r in rows if has_content(r)]


def detect_kind(rows):
    if not rows:
        return "leer"
    cols = set(rows[0].keys())
    if {"Position Create Time", "Position Update Time", "Pnl"} <= cols:
        return "positions"
    if {"Trade Type", "Position Balance"} <= cols:
        return "trading"
    if {"Type", "Before Balance", "After Balance"} <= cols:
        return "funding"
    if {"Einzahlungsadresse"} <= cols or {"Deposit address"} <= cols:
        return "deposit"
    return "unbekannt"


# --- Funding History -------------------------------------------------------

FUNDING_MAP = {
    # OKX-Bezeichnung -> (tx_type, tax_bucket)
    "deposit":                    ("deposit", "neutral"),
    "withdrawal":                 ("withdrawal", "neutral"),
    "to unified trading account": ("transfer", "neutral"),
    "from unified trading account": ("transfer", "neutral"),
    "transfer in":                ("transfer", "neutral"),
    "transfer out":               ("transfer", "neutral"),
    # "Received" ist OKX' Sammelbegriff fuer Gutschriften ohne eigene
    # Gegenleistung: Cashback, Prämien, Referral-Boni, Airdrops. Best-guess-
    # Einordnung als sonstige Einkuenfte (§22 Nr. 3) - wie bei allen
    # Steuertopf-Zuordnungen in diesem Tool keine gesicherte Rechtslage,
    # siehe Hinweis auf dem Report-Deckblatt. Bei Bedarf im "Prüfen"-Tab auf
    # einen anderen Topf umbuchen.
    "received":                   ("earn_reward", "par22"),
}


def import_funding(conn, rows, meta, source):
    added, skipped, unknown_types = 0, 0, set()

    for r in rows:
        raw_type = (r.get("Type") or "").strip()
        key = raw_type.lower()
        tx_type, bucket = FUNDING_MAP.get(key, ("adjustment", "unknown"))
        if key not in FUNDING_MAP:
            unknown_types.add(raw_type)

        tx = L.Transaction(
            ts_utc=to_utc(r["Time"], meta["tz_offset"]),
            tx_type=tx_type, account="funding", tax_bucket=bucket,
            source=source, external_id=f"fund-{r['id']}",
            note=raw_type, raw=r,
            entries=[L.Entry(r["Symbol"], L.D(r["Amount"]))],
        )
        if L.add_transaction(conn, tx) is not None:
            added += 1
        else:
            skipped += 1
    return added, skipped, unknown_types


# --- Trading History -------------------------------------------------------

def foreign_pot_transfers(rows):
    """Transfer-Zeilen, die NICHT ins Trading-Guthaben gehen.

    Die Spalte "Balance" ist der Kontostand der Waehrung nach der Zeile. Bei
    einer echten Umbuchung gilt: Stand davor + Betrag = Stand danach. OKX
    schreibt aber auch Transfers in separate Toepfe (z. B. Bonus/Gutschein)
    in die Trading History - dann beginnt "Balance" bei 0, und die naechste
    Zeile zeigt wieder den alten Kontostand. Solche Zeilen werden nicht
    gebucht, sonst waere der Bestand zu hoch. Erkannt am 16.11.2026:
    "Transfer" ohne Action, +18,70 USDC, Balance 18,70 statt 19,1966."""
    def key(r):
        return (r.get("Time") or "", int(r["id"]) if str(r.get("id", "")).isdigit() else 0)
    last, foreign = {}, set()
    for r in sorted(rows, key=key):
        unit = (r.get("Balance Unit") or "").strip()
        try:
            bal = L.D(r.get("Balance") or "0")
            chg = L.D(r.get("Balance Change") or "0")
        except Exception:
            continue
        if not unit:
            continue
        if (r.get("Trade Type") or "").strip() == "Transfer" and unit in last \
                and abs(last[unit] + chg - bal) > Decimal("0.000001"):
            foreign.add(r["id"])
            continue          # Kontostand des Trading-Kontos nicht fortschreiben
        last[unit] = bal
    return foreign


def import_trading(conn, rows, meta, source, notes=None):
    added, skipped, unknown = 0, 0, set()
    off = meta["tz_offset"]
    foreign = foreign_pot_transfers(rows)

    # Convert-Buchungen kommen als zwei Zeilen mit derselben Order id und
    # gehoeren zu einer Transaktion zusammen.
    spot_groups = {}
    for r in rows:
        if (r.get("Trade Type") or "").strip() == "Spot":
            spot_groups.setdefault(r["Order id"] or ("missing-id-"+str(r["id"])), []).append(r)

    for order_id, legs in spot_groups.items():
        # Merge by immutable OKX row ID, not only Order ID: later files can
        # contain new fills of an order already partly imported.
        ext = f"spot-{order_id}"
        old = conn.execute("SELECT id, ts_utc, raw FROM transactions WHERE source=? AND external_id=?",
                           (source, ext)).fetchone()
        merged = {}
        if old:
            prior = json.loads(old["raw"] or "{}").get("legs", [])
            if not prior:
                if notes is not None:
                    notes.append(f"Spot-Order {order_id}: vorhandene Buchung ohne Rohdaten; bitte manuell prüfen.")
                skipped += 1
                continue
            # Legacy raw legs lack UTC timestamps. Recover the offset from
            # the first leg (the timestamp stored by the original importer).
            legacy_offset = (datetime.fromisoformat(prior[0]["Time"]) -
                             datetime.fromisoformat(old["ts_utc"].rstrip("Z")))
            for leg in prior:
                leg = dict(leg)
                leg["_utc"] = leg.get("_utc") or to_utc(leg["Time"], legacy_offset)
                merged[str(leg["id"])] = leg
        fresh = 0
        for leg in legs:
            key = str(leg["id"])
            if key not in merged:
                leg = dict(leg)
                leg["_utc"] = to_utc(leg["Time"], off)
                merged[key] = leg
                fresh += 1
        if not fresh:
            skipped += 1
            continue
        legs = sorted(merged.values(), key=lambda leg: (leg["_utc"], str(leg["id"])))
        amounts = {}
        for leg in legs:
            for asset, kind, value in ((leg["Balance Unit"], "principal", L.D(leg["Balance Change"])),
                                       (leg["Fee Unit"], "fee", L.D(leg["Fee"]))):
                if value:
                    k = (asset, kind)
                    amounts[k] = amounts.get(k, Decimal(0)) + value
        entries = [L.Entry(a, value, k) for (a, k), value in amounts.items() if value]
        if not entries:
            continue
        principal = [e.amount for e in entries if e.kind == "principal"]
        ambiguous = (not any(x > 0 for x in principal) or not any(x < 0 for x in principal)
                     or len({leg["_utc"][:10] for leg in legs}) > 1
                     or order_id.startswith("missing-id-"))
        first = legs[0]
        raw = {"legs": legs, "spotAmbiguous": ambiguous}
        tx = L.Transaction(
            ts_utc=first["_utc"], tx_type="trade_spot", account="trading", tax_bucket="par23",
            source=source, external_id=ext,
            note=f"{first['Symbol']} @ {first['Filled Price']}",
            raw=raw, entries=entries)
        if old:
            tx.validate()
            with conn:
                conn.execute("UPDATE transactions SET ts_utc=?, raw=? WHERE id=?",
                             (tx.ts_utc, json.dumps(raw, ensure_ascii=False), old["id"]))
                conn.execute("DELETE FROM entries WHERE transaction_id=?", (old["id"],))
                conn.executemany("""INSERT INTO entries(transaction_id,asset,amount,kind)
                                    VALUES(?,?,?,?)""",
                                 [(old["id"], e.asset, L.dstr(e.amount), e.kind) for e in entries])
            if notes is not None:
                notes.append(f"Spot-Order {order_id}: {fresh} weitere Zeile(n) ergänzt.")
            added += 1
        elif L.add_transaction(conn, tx) is not None:
            added += 1
        else:
            skipped += 1

    for r in rows:
        trade_type = (r.get("Trade Type") or "").strip()
        action = (r.get("Action") or "").strip()
        if trade_type == "Spot":
            continue  # oben schon verarbeitet

        ts = to_utc(r["Time"], off)
        ext = f"trade-{r['id']}"
        if trade_type == "Futures":
            # Auch Trades ohne PnL/Gebühr sind für die Positionsgröße relevant.
            conn.execute("""INSERT INTO futures_rows (source, external_id, ts_utc, raw)
                VALUES (?, ?, ?, ?) ON CONFLICT(source, external_id) DO UPDATE SET
                ts_utc=excluded.ts_utc, raw=excluded.raw""",
                (source, ext, ts, json.dumps(r, ensure_ascii=False)))
        entries = []

        if r["id"] in foreign:
            # Nicht buchen - und eine aus einem frueheren Import schon
            # vorhandene Buchung wieder entfernen.
            gone = conn.execute(
                "DELETE FROM transactions WHERE source = ? AND external_id = ?",
                (source, ext)).rowcount
            if notes is not None:
                notes.append(
                    f"{dict(r).get('Time')} (Zeitzone der Datei): „Transfer“ "
                    f"{r.get('Balance Change')} {r.get('Balance Unit')} nicht gebucht – "
                    "der Kontostand des Trading-Kontos hat sich dadurch nicht verändert "
                    "(separater OKX-Topf, z. B. Bonus/Gutschein)."
                    + (" Die früher importierte Buchung wurde entfernt." if gone else ""))
            continue

        if trade_type == "Transfer":
            tx_type, bucket = "transfer", "neutral"
            chg = L.D(r["Balance Change"])
            if chg != 0:
                entries.append(L.Entry(r["Balance Unit"], chg))

        elif "Funding fee" in action:
            # Funding schlaegt sich in der Positionsmargin nieder, nicht im
            # freien Guthaben. In der Spalte Balance Change steht deshalb 0 -
            # der Betrag steht in PnL.
            tx_type, bucket = "funding_fee", "par20"
            amount = L.D(r["PnL"])
            if amount != 0:
                entries.append(L.Entry(r["Fee Unit"] or "USDC", amount, "funding"))

        elif trade_type == "Futures":
            # Der Margin-Umzug ist kein Abgang. Bestandswirksam sind nur
            # Gebuehr und realisierter Gewinn.
            tx_type, bucket = "trade_derivative", "par20"
            pnl = L.D(r["PnL"])
            fee = L.D(r["Fee"])
            if pnl != 0:
                entries.append(L.Entry(r["Fee Unit"] or "USDC", pnl, "pnl"))
            if fee != 0:
                entries.append(L.Entry(r["Fee Unit"] or "USDC", fee, "fee"))

        else:
            tx_type, bucket = "adjustment", "unknown"
            unknown.add(f"{trade_type} / {action}")
            chg = L.D(r["Balance Change"])
            if chg != 0:
                entries.append(L.Entry(r["Balance Unit"], chg))

        if not entries:
            continue  # z.B. Futures-Kauf ohne Gebuehr: nichts zu buchen

        tx = L.Transaction(
            ts_utc=ts, tx_type=tx_type, account="trading", tax_bucket=bucket,
            source=source, external_id=ext,
            note=f"{r['Symbol']} {action}".strip(), raw=r, entries=entries,
        )
        if L.add_transaction(conn, tx) is not None:
            added += 1
        else:
            skipped += 1

    return added, skipped, unknown


# --- Position History (nur Journal, keine Buchung) -------------------------

def _pos_key(inst, opened_utc, direction, margin_mode):
    return "|".join([inst, opened_utc, direction or "", margin_mode or ""])


def import_position_history(conn, rows, meta):
    """Speichert geschlossene Positionen fuer das Journal.

    Bewusst KEINE Transaktion: Gewinn, Gebuehren und Funding derselben
    Positionen kommen schon ueber die Trading History ins Ledger. Hier wird
    nur abgelegt, was OKX je Position zusammenfasst.

    Schluessel ist Instrument + Eroeffnungszeit + Richtung + Margin-Modus.
    Ein spaeterer Export derselben Position (z.B. nachdem sie weiter
    teilgeschlossen wurde) ueberschreibt den alten Stand, statt eine zweite
    Zeile anzulegen. Gibt (neu, aktualisiert, unveraendert) zurueck."""
    off = meta["tz_offset"]
    added = updated = same = 0
    fields = ("instrument", "opened_utc", "closed_utc", "direction", "margin_mode",
              "leverage", "max_qty", "closed_qty", "avg_open", "avg_close",
              "margin_ccy", "pnl", "pnl_ratio", "fee", "funding_fee", "liq_fee",
              "close_type", "face_value", "multiplier")
    for r in rows:
        g = lambda k: (r.get(k) or "").strip()
        inst = g("Instrument Name")
        if not inst or not g("Position Create Time"):
            continue
        num = lambda k: L.dstr(L.D(g(k) or "0")) if g(k) not in ("", "-") else None
        rec = {
            "instrument": inst,
            "opened_utc": to_utc(g("Position Create Time"), off),
            "closed_utc": to_utc(g("Position Update Time") or g("Position Create Time"), off),
            "direction": g("Direction").lower() or None,
            "margin_mode": g("Margin Mode").lower() or None,
            "leverage": num("Leverage"),
            "max_qty": num("Max Position Quantity"),
            "closed_qty": num("Total Close Quantity"),
            "avg_open": num("Average Open Price"),
            "avg_close": num("Average Close Price"),
            "margin_ccy": g("Margin Currency") if g("Margin Currency") not in ("", "-") else None,
            "pnl": num("Pnl") or "0",
            "pnl_ratio": num("Pnl Ratio"),
            "fee": num("Fee") or "0",
            "funding_fee": num("Funding Fee") or "0",
            "liq_fee": num("Liquidation Clearance Fee") or "0",
            "close_type": g("Type") or None,
            "face_value": num("Contract Face Value"),
            "multiplier": num("Contract Multiplier"),
        }
        key = _pos_key(inst, rec["opened_utc"], rec["direction"], rec["margin_mode"])
        old = conn.execute("SELECT * FROM closed_positions WHERE pos_key = ?",
                           (key,)).fetchone()
        if old and all((old[f] or None) == (rec[f] or None) for f in fields):
            same += 1
            continue
        conn.execute(
            f"""INSERT OR REPLACE INTO closed_positions
                (pos_key, {", ".join(fields)}, raw, imported_at)
                VALUES (?, {", ".join("?" for _ in fields)}, ?, ?)""",
            (key, *[rec[f] for f in fields],
             json.dumps(r, ensure_ascii=False), L.now_utc()))
        if old:
            updated += 1
        else:
            added += 1
    conn.commit()
    return added, updated, same


# --- Position aus der Trading History ableiten -----------------------------

def derive_positions(rows, meta, ct_val=DEFAULT_CT_VAL, ct_val_map=None):
    """Rekonstruiert offene Futures-Positionen, getrennt je Instrument.
    Geschlossene Positionen (Saldo null) fallen raus.

    ct_val_map: {instrument: Decimal} - von Hand bestaetigte oder von OKX live
    aufgeloeste Kontraktgroessen aus frueheren Sitzungen. Greift nur, wenn
    die Datei selbst keine 'Trading Unit' angibt (aeltere Exporte) - die
    Spalte in der aktuellen Datei ist immer die zuverlaessigste Quelle."""
    ct_val_map = ct_val_map or {}
    by_inst = {}
    for r in rows:
        if (r.get("Trade Type") or "").strip() != "Futures":
            continue
        by_inst.setdefault(r["Symbol"], []).append(r)

    out = []
    for inst, fut in by_inst.items():
        # Einheitliche Reihenfolge auch bei mehreren Trades in derselben Sekunde.
        def order(r):
            ident = str(r.get("id") or "")
            return (r["Time"], int(ident) if ident.isdigit() else 0, ident)
        fut = sorted(fut, key=order)
        opens = [r for r in fut
                 if (r.get("Action") or "").strip() in ("Buy", "Sell")]
        from_csv = next((v for r in fut
                         if (v := _parse_trading_unit(r.get("Trading Unit"))) is not None), None)
        inst_ct_val = from_csv if from_csv is not None else ct_val_map.get(inst, ct_val)
        contracts = avg_entry = margin = Decimal(0)
        cycle_start = None
        for r in opens:
            side = Decimal(1) if r["Action"].strip() == "Buy" else Decimal(-1)
            delta = side * abs(L.D(r["Amount"]))
            if not delta:
                continue
            price = L.D(r["Filled Price"])
            new = contracts + delta
            if not contracts:
                cycle_start = order(r)
                margin = Decimal(0)
            if not contracts or contracts * delta > 0:
                avg_entry = (abs(contracts) * avg_entry + abs(delta) * price) / abs(new)
            elif new == 0:
                avg_entry = Decimal(0)
            elif new * contracts < 0:
                # Richtungswechsel: nur der überstehende Trade eröffnet die neue Position.
                avg_entry = price
                cycle_start = order(r)
                # A reversal closes the old position and opens a new one.
                # Position Balance, if supplied, is the new margin.
                if (r.get("Position Balance") or "").strip():
                    margin = L.D(r["Position Balance"]) - L.D(r["Position Change"])
            # Reine Teilschließung verändert den Einstand der Restposition nicht.
            contracts = new
            margin += L.D(r["Position Change"])

        # Plausibilisierung gegen OKX: Jede Funding-Zeile nennt in "Amount"
        # die Positionsgroesse in Kontrakten zu diesem Zeitpunkt. Beginnt die
        # Datei erst nach der Eroeffnung der Position (z. B. Export ab 19.08.,
        # Position seit Juli), fehlen Kaeufe und die Summe der Orders ist zu
        # klein. Massgeblich ist dann: letzte Funding-Zeile + Orders danach.
        partial = False
        fund_rows = [r for r in fut if "Funding fee" in (r.get("Action") or "")]
        if fund_rows:
            last_f = max(fund_rows, key=order)
            # Vorzeichen aus den bekannten Orders vor der Funding-Zeile,
            # sonst ggf. explizite Positionsrichtung (bei Teilhistorie nur Näherung).
            before = sum(((Decimal(1) if r["Action"].strip() == "Buy" else Decimal(-1))
                          * abs(L.D(r["Amount"])) for r in opens if order(r) <= order(last_f)), Decimal(0))
            direction = str(last_f.get("Direction") or last_f.get("Position Side") or "").lower()
            sign = Decimal(-1) if direction == "short" or (direction != "long" and before < 0) else Decimal(1)
            after = sum(((Decimal(1) if r["Action"].strip() == "Buy" else Decimal(-1))
                         * abs(L.D(r["Amount"])) for r in opens if order(r) > order(last_f)),
                        Decimal(0))
            okx_contracts = sign * abs(L.D(last_f["Amount"])) + after
            if okx_contracts != contracts:
                partial = True
                contracts = okx_contracts
                # Keine belastbare Einstandsbasis bei unvollständiger Historie:
                # vorhandene Durchschnittsschätzung bleibt ausdrücklich markiert.
                if not avg_entry and opens:
                    avg_entry = L.D(opens[-1]["Filled Price"])
        if not opens:
            partial = True

        if contracts == 0:
            continue  # glattgestellt, keine offene Position mehr

        current = fut if partial or cycle_start is None else [r for r in fut if order(r) >= cycle_start]
        funding = sum((L.D(r["PnL"]) for r in current
                       if "Funding fee" in r["Action"]), Decimal(0))
        fees = sum((L.D(r["Fee"]) for r in current), Decimal(0))
        size = contracts * inst_ct_val
        latest = max(fut, key=order)
        if partial and (latest.get("Position Balance") or "").strip():
            # Positionsmarge laut OKX statt der aus unvollstaendigen Orders
            # aufsummierten Marge.
            margin = L.D(latest["Position Balance"]) - funding
        base = inst.split("-")[0] if "-" in inst else inst

        out.append({
            "instrument": inst,
            "base": base,
            "side": "long" if contracts > 0 else "short",
            "contracts": contracts,
            "size": size,
            "ct_val": inst_ct_val,
            # Bei Teilhistorie: Durchschnitt der in der Datei enthaltenen Orders
            # (Naeherung); eine gespeicherte Position aus vollstaendigerer
            # Datei hat Vorrang (webapi).
            "avg_entry": avg_entry,
            "initial_margin": margin,
            "funding": funding,
            "fees": fees,
            "margin_balance": margin + funding,
            "partial": partial,
            "settle_ccy": latest["Fee Unit"] or "USDC",
            "as_of": to_utc(latest["Time"], meta["tz_offset"]),
            "cycleStart": (to_utc(cycle_start[0], meta["tz_offset"]) + "#" + cycle_start[2]) if cycle_start else None,
        })

    return sorted(out, key=lambda p: p["instrument"])
def positions_from_db(conn, ct_val_map=None):
    """Offene Positionen aus ALLEN importierten Trading-Zeilen (alle Dateien,
    alle Zeitraeume) statt nur aus der gerade importierten Datei. Die
    Originalzeilen liegen als raw-JSON an den Buchungen; die Zeit wird durch
    den UTC-Zeitstempel der Buchung ersetzt, weil Dateien mit verschiedenen
    Zeitzonen exportiert sein koennen."""
    rows = {}
    # Vorhandene Installationen: Fallback auf die Rohdaten der alten Buchungen.
    # Neue Importe speichern zusätzlich auch Futures-Zeilen ohne Ledgerbewegung.
    for t in conn.execute(
            """SELECT source, external_id, ts_utc, raw FROM transactions
               WHERE tx_type IN ('trade_derivative', 'funding_fee') AND raw IS NOT NULL
               UNION ALL SELECT source, external_id, ts_utc, raw FROM futures_rows"""):
        try:
            r = json.loads(t["raw"])
        except (ValueError, TypeError):
            continue
        if not isinstance(r, dict) or (r.get("Trade Type") or "").strip() != "Futures":
            continue
        r = dict(r)
        r["Time"] = t["ts_utc"][:19].replace("T", " ")
        rows[(t["source"], t["external_id"])] = r
    return derive_positions(list(rows.values()), {"tz_offset": timedelta(0)}, ct_val_map=ct_val_map)


# --- Einstieg --------------------------------------------------------------

def find_duplicate_run(conn, file_sha256):
    """Wurde exakt diese Datei (byteidentisch) schon einmal importiert?"""
    row = conn.execute(
        """SELECT id, started_at, filename, rows_imported FROM import_runs
           WHERE file_sha256 = ? ORDER BY id LIMIT 1""",
        (file_sha256,)).fetchone()
    return dict(row) if row else None


def import_file(conn, path, source=None):
    path = Path(path)
    # Stabile, dateinamen-unabhaengige Quelle: der Duplikatschutz beruht auf
    # (source, external_id). Wuerde der Dateiname mit einfliessen, wuerde ein
    # erneuter Export unter anderem Namen (z.B. "export (1).csv") dieselben
    # Vorgaenge einfach nochmal buchen.
    source = source or "okx_csv"
    file_sha256 = L.sha256_file(path)

    # Byteidentische Datei schon einmal importiert? Frueher wurde dann gar
    # nicht mehr gelesen - man konnte nicht sehen, ob die Datei ueberhaupt
    # verstanden wurde. Jetzt wird trotzdem gelesen; doppelte Buchungen
    # verhindert ohnehin der Schluessel (source, external_id).
    dupe = find_duplicate_run(conn, file_sha256)

    meta, rows = read_okx_csv(path)
    kind = detect_kind(rows)

    if kind == "funding":
        added, skipped, unknown = import_funding(conn, rows, meta, source)
    elif kind == "trading":
        trade_notes = []
        added, skipped, unknown = import_trading(conn, rows, meta, source, notes=trade_notes)
    elif kind == "positions":
        added, updated, skipped = import_position_history(conn, rows, meta)
        unknown = set()
    elif kind in ("deposit", "leer"):
        added = skipped = 0
        unknown = set()
    else:
        raise ImportError_(
            "Dateiformat nicht erkannt. Erwartet wird ein Export aus dem "
            "OKX Order Center (Funding History, Trading History oder "
            "Position History).")

    warnings = []
    if kind == "trading" and trade_notes:
        warnings.extend(trade_notes)
    if rows and not meta["tz_found"]:
        warnings.append(
            "In der Kopfzeile steht keine Zeitzone. Es wurde UTC angenommen. "
            "Falls der Export in einer anderen Zeitzone erstellt wurde, sind "
            "die Zeitstempel verschoben.")
    if kind == "leer":
        warnings.append("Die Datei enthält keine Datenzeilen, nur Spaltennamen.")
    if dupe:
        warnings.append(
            f"Diese Datei wurde bereits am {dupe['started_at'][:16].replace('T',' ')} "
            f"importiert. Erneut gelesen: {len(rows)} Zeilen, davon {added} neu und "
            f"{skipped} schon vorhanden.")

    conn.execute(
        """INSERT INTO import_runs (started_at, source, filename, file_sha256, rows_read,
                                    rows_imported, rows_skipped, note)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (L.now_utc(), source, path.name, file_sha256, len(rows), added, skipped,
         json.dumps({"kind": kind, "tz": meta["tz_label"],
                     "unknown": sorted(unknown)}, ensure_ascii=False)))
    conn.commit()

    ct_val_map = {}
    row = conn.execute("SELECT value FROM app_state WHERE key = 'instmap'").fetchone()
    if row:
        try:
            for inst, m in json.loads(row["value"]).items():
                if m.get("ctVal"):
                    ct_val_map[inst] = L.D(m["ctVal"])
        except (ValueError, TypeError, KeyError):
            pass
    # Aus allen importierten Daten, nicht nur aus dieser Datei (sonst fehlen
    # Kaeufe vor dem Exportzeitraum); Rueckfall auf die Datei allein.
    positions = []
    # Ein leeres Resultat kann eine vollständige Schließung sein. Kein Fallback
    # auf eine Teil-Datei, die alte Positionen fälschlich wieder eröffnet.
    has_futures = kind == "trading" and any(
        (r.get("Trade Type") or "").strip() == "Futures" for r in rows)
    if has_futures:
        positions = positions_from_db(conn, ct_val_map)

    extra = {}
    if kind == "positions":
        extra = {"updated": updated, "journalOnly": True}

    return {
        **extra,
        "duplicate": bool(dupe),
        "kind": kind,
        "timezone": meta["tz_label"],
        "rowsRead": len(rows),
        "imported": added,
        "skipped": skipped,
        "unknown": sorted(unknown),
        "warnings": warnings,
        "positions": positions,
        "positionsUpdated": has_futures,
    }


# --- Wallet-Bestand (Trezor o.ae.) per Bestands-CSV --------------------------

WALLET_SOURCE = "wallet_csv"

_LOT_COLS = {
    "date":   {"datum", "date", "kaufdatum", "kaufdatum (original)"},
    "asset":  {"asset", "coin", "waehrung", "währung", "symbol", "token"},
    "qty":    {"menge", "amount", "anzahl", "qty", "quantity"},
    "cost":   {"eur-kosten", "eur_kosten", "eurkosten", "kosten", "kosten (eur)",
               "cost", "cost_eur", "einstandspreis", "einstand", "kaufpreis"},
    "origin": {"herkunft", "notiz", "note", "origin", "quelle", "bemerkung"},
}


def _lot_number(raw):
    """Zahl aus CSV-Text. Akzeptiert 1234.56, 1234,56, 1.234,56 und 1,234.56.
    Gibt None zurueck, wenn es keine Zahl ist."""
    t = (raw or "").strip().replace("€", "").replace("EUR", "").replace(" ", "")
    t = t.replace("'", "")
    if not t:
        return None
    if "," in t and "." in t:
        # Das zuletzt vorkommende Zeichen ist das Dezimalzeichen.
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")
        else:
            t = t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".")
    try:
        v = Decimal(t)
        return v if v.is_finite() else None
    except Exception:
        return None


def _lot_date(raw):
    """Datum als YYYY-MM-DD. Akzeptiert JJJJ-MM-TT, TT.MM.JJJJ, TT.MM.JJ und
    ISO-Zeitstempel."""
    t = (raw or "").strip()
    if not t:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(t[:10] if fmt.startswith("%Y-") else t, fmt) \
                .date().isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def parse_wallet_lots(text):
    """Liest die Bestands-CSV. Gibt (lots, problems) zurueck. Jede Zeile ist
    EIN Kauf mit seinem ursprünglichen Kaufdatum und Kaufpreis - nicht das
    Datum des Transfers auf die Wallet. Fehlerhafte Zeilen werden mit
    Zeilennummer gemeldet und uebersprungen, die uebrigen trotzdem gelesen."""
    text = (text or "").lstrip("﻿")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ImportError_("Die Datei enthält keine Zeilen.")

    header_line = lines[0]
    counts = {d: header_line.count(d) for d in (";", ",", "\t")}
    delim = max(counts, key=counts.get)
    if counts[delim] == 0:
        raise ImportError_(
            "Kein Trennzeichen erkennbar. Erwartet: Datum, Asset, Menge, "
            "EUR-Kosten, Herkunft (getrennt durch Komma oder Semikolon).")

    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
    rows = list(reader)
    header = [h.strip().lower() for h in rows[0]]
    idx = {}
    for key, names in _LOT_COLS.items():
        for i, h in enumerate(header):
            if h in names:
                idx[key] = i
                break
    missing = [k for k in ("date", "asset", "qty", "cost") if k not in idx]
    if missing:
        label = {"date": "Datum", "asset": "Asset", "qty": "Menge",
                 "cost": "EUR-Kosten"}
        raise ImportError_(
            "Das ist keine Bestands-CSV. Es fehlen die Spalten: "
            + ", ".join(label[m] for m in missing)
            + ". Erwartet: Datum, Asset, Menge, EUR-Kosten, Herkunft.")

    def cell(r, key):
        i = idx.get(key)
        return r[i].strip() if i is not None and i < len(r) else ""

    today = datetime.now(timezone.utc).date().isoformat()
    lots, problems = [], []
    for n, r in enumerate(rows[1:], start=2):
        d = _lot_date(cell(r, "date"))
        asset = cell(r, "asset").upper()
        qty = _lot_number(cell(r, "qty"))
        cost = _lot_number(cell(r, "cost"))
        origin = cell(r, "origin")

        err = None
        if d is None:
            err = f"Datum „{cell(r, 'date')}“ nicht lesbar (erwartet JJJJ-MM-TT)"
        elif d > today:
            err = f"Datum {d} liegt in der Zukunft"
        elif not re.fullmatch(r"[A-Z0-9]{2,15}", asset):
            err = f"Asset „{cell(r, 'asset')}“ ungültig"
        elif asset == "EUR":
            err = "EUR ist kein Krypto-Bestand"
        elif qty is None or qty <= 0:
            err = f"Menge „{cell(r, 'qty')}“ ist keine positive Zahl"
        elif cost is None or cost < 0:
            err = f"EUR-Kosten „{cell(r, 'cost')}“ keine gültige Zahl"
        if err:
            problems.append({"line": n, "problem": err})
            continue
        lots.append({"line": n, "date": d, "asset": asset, "qty": qty,
                     "cost": cost, "origin": origin})
    return lots, problems


def import_wallet_lots(conn, text, filename="bestand.csv"):
    """Ersetzt den bisherigen Wallet-Bestand durch den Inhalt der CSV.

    Die Datei gilt als vollstaendiger Stand des Bestands. Fruehere Zeilen aus
    einer Bestands-CSV werden deshalb zuerst entfernt - so entstehen weder
    Doppelbuchungen noch bleiben korrigierte Zeilen in alter Fassung stehen.
    Von Hand angelegte Buchungen und OKX-Importe bleiben unberuehrt."""
    lots, problems = parse_wallet_lots(text)
    existing = conn.execute("SELECT COUNT(*) FROM transactions WHERE source = ?", (WALLET_SOURCE,)).fetchone()[0]
    if not lots or problems:
        return {
            "kind": "wallet", "timezone": None, "rowsRead": len(lots) + len(problems),
            "imported": 0, "skipped": len(lots) + len(problems), "replaced": 0,
            "problems": problems, "unknown": [], "positions": [],
            "warnings": ["Import abgebrochen: Bitte alle fehlerhaften Zeilen korrigieren. "
                         "Der bisherige Bestand wurde nicht verändert."],
        }

    # A snapshot of remaining holdings must not erase acquisition lots used
    # by recorded historical sales or transfers. Ask for the full buy history.
    has_spends = conn.execute("""SELECT 1 FROM transactions t JOIN entries e
                                ON t.id=e.transaction_id WHERE t.account='wallet'
                                AND t.source != ? AND CAST(e.amount AS REAL)<0 LIMIT 1""",
                              (WALLET_SOURCE,)).fetchone()
    if existing and has_spends:
        from collections import Counter
        old_lots = Counter((r["ts_utc"][:10], r["asset"], L.D(r["amount"]), L.D(r["eur_value"]))
                           for r in conn.execute("""SELECT t.ts_utc,e.asset,e.amount,e.eur_value
                              FROM transactions t JOIN entries e ON t.id=e.transaction_id
                              WHERE t.source=?""", (WALLET_SOURCE,)))
        new_lots = Counter((x["date"], x["asset"], x["qty"], x["cost"]) for x in lots)
        if old_lots - new_lots:
            return {"kind":"wallet", "timezone":None, "rowsRead":len(lots),
                    "imported":0,"skipped":len(lots),"replaced":0,"problems":[],
                    "unknown":[],"positions":[],
                    "warnings":["Import abgebrochen: In der Trezor-Historie gibt es Abgänge. "
                                "Bitte alle bisherigen Anschaffungslots einschließlich bereits "
                                "verkaufter Coins in der CSV behalten. Bestand unverändert."]}
    replaced = L.delete_by_source(conn, WALLET_SOURCE)

    seen = {}
    for lot in lots:
        key = (lot["date"], lot["asset"], L.dstr(lot["qty"]), L.dstr(lot["cost"]),
               lot["origin"])
        seen[key] = seen.get(key, 0) + 1
        ext = "lot-" + L.hashlib.sha1(
            ("|".join(map(str, key)) + f"#{seen[key]}").encode("utf-8")).hexdigest()[:16]
        L.add_transaction(conn, L.Transaction(
            ts_utc=f"{lot['date']}T00:00:00Z", tx_type="deposit",
            account="wallet", tax_bucket="neutral", source=WALLET_SOURCE,
            external_id=ext,
            note=lot["origin"] or "Wallet-Bestand",
            entries=[L.Entry(lot["asset"], lot["qty"], "principal",
                             eur_value=lot["cost"])],
            raw={"line": lot["line"], "file": filename},
        ))
    conn.commit()

    warnings = []
    zero_cost = [l for l in lots if l["cost"] == 0]
    if zero_cost:
        warnings.append(
            f"{len(zero_cost)} Zeile(n) mit 0 € Kosten (z.B. Airdrop/Geschenk). "
            "Ein späterer Verkauf wird dann in voller Höhe als Gewinn gerechnet.")
    if replaced:
        warnings.append(
            f"{replaced} Zeile(n) aus einem früheren Bestandsimport wurden durch "
            "diese Datei ersetzt.")

    conn.execute(
        """INSERT INTO import_runs (started_at, source, filename, file_sha256, rows_read,
                                    rows_imported, rows_skipped, note)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (L.now_utc(), WALLET_SOURCE, filename, None, len(lots) + len(problems),
         len(lots), len(problems),
         json.dumps({"kind": "wallet", "tz": "UTC", "unknown": []},
                    ensure_ascii=False)))
    conn.commit()

    by_asset = {}
    for l in lots:
        a = by_asset.setdefault(l["asset"], {"qty": Decimal(0), "cost": Decimal(0), "n": 0})
        a["qty"] += l["qty"]; a["cost"] += l["cost"]; a["n"] += 1

    return {
        "kind": "wallet", "timezone": "UTC", "rowsRead": len(lots) + len(problems),
        "imported": len(lots), "skipped": len(problems), "replaced": replaced,
        "problems": problems, "unknown": [], "positions": [],
        "warnings": warnings,
        "summary": [{"asset": a, "qty": v["qty"], "cost": v["cost"], "count": v["n"]}
                    for a, v in sorted(by_asset.items())],
    }
