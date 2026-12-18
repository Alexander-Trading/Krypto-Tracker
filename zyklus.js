/* Zyklus-Dashboard: Boden-/Top-Indikatoren fuer Bitcoin.
 *
 * Laeuft komplett im Browser, unabhaengig von Pyodide. Datenquellen (alle
 * kostenlos, ohne Schluessel):
 *   - Kurs-Historie: blockchain.com Charts-API (seit 2010), Ersatz: OKX
 *     Index-Kerzen (paginiert, ca. 7 Jahre); dazu die letzten OKX-Tageskerzen.
 *   - On-Chain: BGeometrics (bitcoin-data.com) - Free-Plan mit 15 Abrufen am
 *     Tag, daher hoechstens einmal pro Tag laden und lokal speichern.
 *   - Fear & Greed: alternative.me
 *   - Funding, Open Interest, Long/Short: OKX Public API
 *
 * Jeder Indikator wird auf 0-100 abgebildet: 0 = historische Boden-Schwelle
 * erreicht, 100 = historische Top-Schwelle erreicht (bei Verhaeltniszahlen
 * auf log-Skala). Der Zyklus-Score ist der Mittelwert aller verfuegbaren
 * Indikatoren.
 */
(function(){
"use strict";

const LS = "kt-zyk-";
const H = 3600e3;
const OKX = "https://www.okx.com";
const BGEO = "https://bitcoin-data.com/v1/";
const GENESIS = Date.UTC(2009, 0, 3);
const HALVINGS = ["2012-11-28", "2016-07-09", "2020-05-11", "2024-04-20", "2028-04-15"];

/* ---------- kleine Helfer ---------- */

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const lin = (v, lo, hi) => clamp((v - lo) / (hi - lo) * 100, 0, 100);
const logm = (v, lo, hi) => v > 0 ? clamp(Math.log(v / lo) / Math.log(hi / lo) * 100, 0, 100) : 0;
const dayStr = ms => new Date(ms).toISOString().slice(0, 10);
const dayMs = d => Date.parse(d + "T00:00:00Z");
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = (v, d = 2) => v == null || !isFinite(v) ? "–"
  : v.toLocaleString("de-DE", {minimumFractionDigits: d, maximumFractionDigits: d});
const usd = v => v == null ? "–" : "$" + Math.round(v).toLocaleString("de-DE");
const dDE = d => d ? d.slice(8, 10) + "." + d.slice(5, 7) + "." + d.slice(0, 4) : "–";

function cacheGet(k, maxAge){
  try{
    const r = JSON.parse(localStorage.getItem(LS + k));
    if(r && (maxAge == null || Date.now() - r.t < maxAge)) return r;
  }catch(e){}
  return null;
}
function cacheSet(k, v){
  try{ localStorage.setItem(LS + k, JSON.stringify({t: Date.now(), v})); }
  catch(e){ /* Speicher voll - dann eben ohne Cache */ }
}

async function getJSON(url, ms = 20000){
  const ac = new AbortController();
  const to = setTimeout(() => ac.abort(), ms);
  try{
    const r = await fetch(url, {signal: ac.signal, cache: "no-store"});
    if(!r.ok) throw new Error("HTTP " + r.status);
    return await r.json();
  }finally{ clearTimeout(to); }
}

/* Gleitender Durchschnitt; null, solange zu wenig Daten */
function sma(a, n){
  const out = new Array(a.length).fill(null);
  let s = 0;
  for(let i = 0; i < a.length; i++){
    s += a[i];
    if(i >= n) s -= a[i - n];
    if(i >= n - 1) out[i] = s / n;
  }
  return out;
}
/* Geometrisches Mittel (fuer AHR999: "Durchschnittskosten" eines Sparplans) */
function gma(a, n){
  return sma(a.map(Math.log), n).map(v => v == null ? null : Math.exp(v));
}
function rsi(a, n = 14){
  const out = new Array(a.length).fill(null);
  let g = 0, l = 0;
  for(let i = 1; i < a.length; i++){
    const ch = a[i] - a[i - 1];
    const up = Math.max(ch, 0), dn = Math.max(-ch, 0);
    if(i <= n){ g += up / n; l += dn / n; if(i === n) out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); }
    else{ g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n; out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); }
  }
  return out;
}

/* ---------- Datenquellen ---------- */

/* Tageskurse als lueckenlose Reihe {days:[], p:[]} */
async function loadPrices(force){
  const c = cacheGet("price", force ? 0 : 12 * H);
  let map = {};
  let src = c ? c.v.src : null;
  if(c){ c.v.d.forEach((d, i) => map[d] = c.v.p[i]); }
  else{
    try{
      const j = await getJSON("https://api.blockchain.info/charts/market-price?timespan=all&sampled=false&format=json&cors=true", 30000);
      (j.values || []).forEach(v => { if(v.y > 0) map[dayStr(v.x * 1000)] = v.y; });
      src = "blockchain.com";
    }catch(e){ map = {}; }
    if(Object.keys(map).length < 1500){
      // Ersatz: OKX-Indexkerzen rueckwaerts blaettern (100 je Abruf)
      let after = "";
      for(let k = 0; k < 28; k++){
        let j;
        try{ j = await getJSON(`${OKX}/api/v5/market/history-index-candles?instId=BTC-USD&bar=1Dutc&limit=100${after ? "&after=" + after : ""}`); }
        catch(e){ break; }
        const rows = j.data || [];
        if(!rows.length) break;
        rows.forEach(r => { map[dayStr(+r[0])] = +r[4]; });
        after = rows[rows.length - 1][0];
      }
      if(Object.keys(map).length) src = "OKX";
    }
  }
  // aktuelle Tage immer frisch von OKX (auch der laufende Tag)
  try{
    const j = await getJSON(`${OKX}/api/v5/market/index-candles?instId=BTC-USD&bar=1Dutc&limit=60`);
    (j.data || []).forEach(r => { map[dayStr(+r[0])] = +r[4]; });
  }catch(e){}
  const keys = Object.keys(map).sort();
  if(!keys.length) throw new Error("Kurs-Historie nicht erreichbar");
  if(!c || force){
    const d = keys, p = keys.map(k => map[k]);
    cacheSet("price", {d, p, src});
  }
  // lueckenlos machen (fehlende Tage mit Vortageskurs)
  const days = [], p = [];
  let last = null;
  for(let t = dayMs(keys[0]); t <= dayMs(keys[keys.length - 1]); t += 864e5){
    const d = dayStr(t);
    if(map[d] != null) last = map[d];
    days.push(d); p.push(last);
  }
  return {days, p, src};
}

/* BGeometrics: Reihe {tag: wert}. Free-Plan: 15 Abrufe/Tag -> 20 h Cache,
   bei Fehler (z. B. 429) den letzten Stand weiterverwenden. */
async function loadBgeo(ep){
  const c = cacheGet("bg-" + ep, 20 * H);
  if(c) return {series: c.v, at: c.t};
  try{
    const j = await getJSON(BGEO + ep, 25000);
    const arr = Array.isArray(j) ? j : (j && j.data) || [];
    const s = {};
    arr.forEach(o => {
      const d = o.d || o.day || o.date || (o.unixTs ? dayStr(o.unixTs * 1000) : null);
      if(!d) return;
      for(const k in o){
        if(["d", "day", "date", "unixTs", "time", "timestamp"].includes(k)) continue;
        const v = parseFloat(o[k]);
        if(isFinite(v)){ s[d.slice(0, 10)] = v; break; }
      }
    });
    if(!Object.keys(s).length) throw new Error("leer");
    cacheSet("bg-" + ep, s);
    return {series: s, at: Date.now()};
  }catch(e){
    const old = cacheGet("bg-" + ep);
    if(old) return {series: old.v, at: old.t, stale: true};
    throw e;
  }
}

async function loadFng(){
  const c = cacheGet("fng", 6 * H);
  if(c) return c.v;
  const j = await getJSON("https://api.alternative.me/fng/?limit=0");
  const s = {};
  (j.data || []).forEach(o => { s[dayStr(+o.timestamp * 1000)] = +o.value; });
  cacheSet("fng", s);
  return s;
}

async function loadDeriv(){
  const c = cacheGet("deriv", 1 * H);
  if(c) return c.v;
  const out = {};
  try{
    const j = await getJSON(`${OKX}/api/v5/public/funding-rate-history?instId=BTC-USDT-SWAP&limit=100`);
    const rows = (j.data || []).map(r => ({t: +r.fundingTime, r: +(r.realizedRate || r.fundingRate)}))
      .filter(r => isFinite(r.r)).sort((a, b) => a.t - b.t);
    if(rows.length > 3){
      const span = (rows[rows.length - 1].t - rows[0].t) / 864e5 || 1;
      const sum = rows.reduce((s, r) => s + r.r, 0);
      // Summe der Saetze / abgedeckte Tage * 365 = % p.a. (Intervall egal)
      out.funding = sum / (span * rows.length / (rows.length - 1)) * 365 * 100;   // n Saetze decken n Intervalle ab
      out.fundingDays = Math.round(span);
      out.fundingLast = rows[rows.length - 1].r * 100;
    }
  }catch(e){}
  try{
    const j = await getJSON(`${OKX}/api/v5/rubik/stat/contracts/open-interest-volume?ccy=BTC&period=1D`);
    const rows = (j.data || []).map(r => ({t: +r[0], oi: +r[1]})).sort((a, b) => a.t - b.t);
    if(rows.length > 30){
      const now = rows[rows.length - 1].oi, ago = rows[rows.length - 31].oi;
      out.oi = now; out.oiChg = (now / ago - 1) * 100;
    }
  }catch(e){}
  try{
    const j = await getJSON(`${OKX}/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy=BTC&period=1D`);
    const rows = (j.data || []).map(r => ({t: +r[0], v: +r[1]})).sort((a, b) => a.t - b.t);
    if(rows.length) out.ls = rows[rows.length - 1].v;
  }catch(e){}
  if(Object.keys(out).length) cacheSet("deriv", out);
  return out;
}

/* ---------- Indikatoren ---------- */

const BG_EPS = ["mvrv-zscore", "nupl", "puell-multiple", "sth-mvrv", "profit-loss"];

function build(P, bg, fng, der){
  const n = P.p.length, p = P.p, last = n - 1;
  const ind = [];
  const s200 = sma(p, 200), s111 = sma(p, 111), s350 = sma(p, 350), s730 = sma(p, 730), s1400 = sma(p, 1400);
  const g200 = gma(p, 200);
  const age = P.days.map(d => (dayMs(d) - GENESIS) / 864e5);
  // Power-Law-Fit (wie AHR999): 10^(5.84*log10(Tage seit Genesis) - 17.01)
  const plaw = age.map(a => Math.pow(10, 5.84 * Math.log10(a) - 17.01));
  // Wochen-RSI: je Tag der RSI der Wochenschlusskurse bis dahin
  const wk = [], wkIdx = [];
  // Fester Wochenschluss (Sonntag UTC); ein Wert gilt erst ab dem
  // Wochenschluss. Rückwärts befüllen würde historische Zukunftsdaten nutzen.
  for(let i = 0; i < n; i++){
    if(new Date(dayMs(P.days[i])).getUTCDay() === 0){ wk.push(p[i]); wkIdx.push(i); }
  }
  const wr = rsi(wk, 14), wrsi = new Array(n).fill(null);
  wkIdx.forEach((i, k) => { for(let j = i; j < (wkIdx[k+1] ?? n); j++) wrsi[j] = wr[k]; });

  const add = (o) => {
    // o.series: Wert je Tagesindex (oder Funktion(index) -> Wert), o.map: Wert -> Score
    const at = i => typeof o.series === "function" ? o.series(i) : o.series[i];
    const v = at(last);
    o.value = v;
    o.score = v == null || !isFinite(v) ? null : o.map(v);
    if(o.hist !== false){
      o.scoreAt = i => { const x = at(i); return x == null || !isFinite(x) ? null : o.map(x); };
    }
    ind.push(o);
  };
  const fromMap = (m) => (i => { const v = m[P.days[i]]; return v == null ? null : v; });
  // letzter verfuegbarer Wert einer Tagesreihe (On-Chain kommt mit 1-2 Tagen Verzug)
  const lastOf = (m) => { const k = Object.keys(m).sort(); return k.length ? {d: k[k.length - 1], v: m[k[k.length - 1]]} : null; };
  const withLast = (m) => { const l = lastOf(m); return i => i === last && l ? l.v : fromMap(m)(i); };

  /* On-Chain */
  if(bg["mvrv-zscore"]) add({id: "mvrvz", g: "chain", name: "MVRV Z-Score", series: withLast(bg["mvrv-zscore"].series),
    fmt: v => fmt(v, 2), lo: 0, hi: 5, map: v => lin(v, 0, 5), loT: "≤ 0", hiT: "≥ 5",
    info: "Marktwert gegen den Realized Value (Durchschnittskosten aller Coins), normiert. Unter 0 lag BTC bisher immer im Boden-Bereich (2015, 2018, 2020, 2022), Werte ab etwa 5–7 markierten frühere Tops. Im letzten Zyklus lag das Top deutlich tiefer (~3,5)."});
  if(bg["nupl"]) add({id: "nupl", g: "chain", name: "NUPL", series: withLast(bg["nupl"].series),
    fmt: v => fmt(v * 100, 1) + " %", map: v => lin(v, 0, 0.7), loT: "≤ 0 %", hiT: "≥ 70 %",
    info: "Net Unrealized Profit/Loss: Anteil des unrealisierten Gewinns am Marktwert. Unter 0 = Kapitulation (Mehrheit im Verlust), über 70 % = Euphorie."});
  if(bg["puell-multiple"]) add({id: "puell", g: "chain", name: "Puell Multiple", series: withLast(bg["puell-multiple"].series),
    fmt: v => fmt(v, 2), map: v => logm(v, 0.5, 2.2), loT: "≤ 0,5", hiT: "≥ 2,2",
    info: "Tägliche Miner-Einnahmen gegen ihren 365-Tage-Schnitt. Niedrig = Miner unter Druck (Boden-Phasen), hoch = Miner verdienen überdurchschnittlich (Top-Phasen)."});
  if(bg["sth-mvrv"]) add({id: "sthmvrv", g: "chain", name: "STH-MVRV", series: withLast(bg["sth-mvrv"].series),
    fmt: v => fmt(v, 2), map: v => logm(v, 0.85, 1.35), loT: "≤ 0,85", hiT: "≥ 1,35",
    info: "Kurs gegen die Einstandskosten der Kurzfrist-Halter (< 155 Tage). Unter 0,85 sitzen neue Käufer tief im Minus – typisch für Kapitulation; über 1,35 sind sie stark im Plus – typisch für überhitzte Phasen."});
  if(bg["profit-loss"]) add({id: "inprofit", g: "chain", name: "Angebot im Gewinn", series: withLast(bg["profit-loss"].series),
    fmt: v => fmt(v > 1.5 ? v : v * 100, 1) + " %", map: v => { const x = v > 1.5 ? v : v * 100; return lin(x, 50, 95); },
    loT: "≤ 50 %", hiT: "≥ 95 %",
    info: "Anteil aller Bitcoin, deren Kurs heute über dem Kaufkurs liegt. Böden lagen bei rund 45–55 %, Tops bei über 95 %."});

  /* Gleitende Durchschnitte und Modelle (aus der Kurs-Historie) */
  add({id: "pi", g: "ma", name: "Pi Cycle Top", series: i => s111[i] != null && s350[i] != null ? s111[i] / (2 * s350[i]) : null,
    fmt: v => fmt(v, 2), map: v => lin(v, 0.5, 1.0), loT: "≤ 0,5", hiT: "≥ 1,0 (Kreuzung)",
    info: "111-Tage-Schnitt geteilt durch das Doppelte des 350-Tage-Schnitts. Kreuzt der kurze den langen (Wert ≥ 1), lag BTC bisher innerhalb weniger Tage am Zyklus-Top (2013, 2017, 2021)."});
  add({id: "mayer", g: "ma", name: "Mayer Multiple", series: i => s200[i] ? p[i] / s200[i] : null,
    fmt: v => fmt(v, 2), map: v => logm(v, 0.8, 2.4), loT: "≤ 0,8", hiT: "≥ 2,4",
    info: "Kurs geteilt durch den 200-Tage-Schnitt. Unter 0,8 = historisch günstige Kaufzonen, über 2,4 = Übertreibung."});
  add({id: "w200", g: "ma", name: "Abstand 200-Wochen-Linie", series: i => s1400[i] ? p[i] / s1400[i] : null,
    fmt: v => fmt(v, 2) + "×", map: v => logm(v, 1.0, 3.5), loT: "≤ 1,0× (auf der Linie)", hiT: "≥ 3,5×",
    extra: () => s1400[last] ? "200-Wochen-Linie: " + usd(s1400[last]) : "",
    info: "Der 200-Wochen-Schnitt war in jedem Bärenmarkt die Untergrenze – Böden lagen auf oder knapp unter der Linie."});
  add({id: "ma2y", g: "ma", name: "2-Jahres-MA-Multiplikator", series: i => s730[i] ? p[i] / s730[i] : null,
    fmt: v => fmt(v, 2) + "×", map: v => logm(v, 1.0, 5.0), loT: "≤ 1× (unter 2J-MA)", hiT: "≥ 5×",
    extra: () => s730[last] ? `2J-MA ${usd(s730[last])} · ×5 = ${usd(s730[last] * 5)}` : "",
    info: "Unter dem 2-Jahres-Schnitt = Kaufzone, über dem Fünffachen = Verkaufszone (Philip Swift)."});
  add({id: "plaw", g: "ma", name: "Power-Law-Abweichung", series: i => p[i] / plaw[i],
    fmt: v => fmt(v, 2) + "×", map: v => logm(v, 0.45, 2.5), loT: "≤ 0,45×", hiT: "≥ 2,5×",
    extra: () => "Modellpreis heute: " + usd(plaw[last]),
    info: "Kurs gegen das langfristige Potenzgesetz-Wachstum (Regenbogen-Logik). Böden lagen bei etwa 0,4–0,55× des Modells, Tops weit darüber – mit abnehmender Übertreibung je Zyklus."});
  add({id: "ahr", g: "ma", name: "AHR999", series: i => g200[i] ? (p[i] / g200[i]) * (p[i] / plaw[i]) : null,
    fmt: v => fmt(v, 2), map: v => logm(v, 0.45, 4.0), loT: "≤ 0,45 (Kaufzone)", hiT: "≥ 4",
    info: "Kombiniert die Abweichung von den 200-Tage-Sparplankosten mit der Power-Law-Bewertung. Unter 0,45 = Kaufzone, 0,45–1,2 = Sparplan-Zone, deutlich darüber = teuer."});
  add({id: "wrsi", g: "ma", name: "Wochen-RSI", series: wrsi,
    fmt: v => fmt(v, 1), map: v => lin(v, 30, 85), loT: "≤ 30", hiT: "≥ 85",
    info: "Relative Stärke auf Wochenbasis (14 Wochen). Unter 30 nur in Kapitulationsphasen, über 85 in Euphorie-Phasen."});

  /* Sentiment und Derivate */
  if(fng) add({id: "fng", g: "sent", name: "Fear & Greed", series: withLast(fng),
    fmt: v => fmt(v, 0), map: v => lin(v, 15, 85), loT: "≤ 15 (extreme Angst)", hiT: "≥ 85 (extreme Gier)",
    info: "Stimmungsindex aus Volatilität, Volumen, Social Media, Dominanz und Trends. Kurzfristig, eher Bestätigung als Signal."});
  if(der && der.funding != null) add({id: "fund", g: "sent", name: "Funding-Rate (Ø " + der.fundingDays + " Tage)",
    series: i => i === last ? der.funding : null, hist: false,
    fmt: v => fmt(v, 1) + " % p.a.", map: v => lin(v, 0, 25), loT: "≤ 0 % (Shorts zahlen)", hiT: "≥ 25 % p.a.",
    extra: () => der.fundingLast != null ? "Letzter Satz: " + fmt(der.fundingLast, 4) + " %" : "",
    info: "Durchschnittliche Funding-Rate des OKX BTC-USDT-Perpetuals, aufs Jahr hochgerechnet. Der Standardsatz von 0,01 % je 8 Stunden entspricht rund 11 % p.a. (neutral). Dauerhaft negativ = Pessimismus (Boden-Phasen), sehr hoch = gehebelte Gier (Top-Phasen)."});

  /* Info ohne Score */
  const info = [];
  let ath = 0, athD = null;
  p.forEach((v, i) => { if(v > ath){ ath = v; athD = P.days[i]; } });
  info.push({name: "Abstand zum Allzeithoch", value: fmt((p[last] / ath - 1) * 100, 1) + " %",
    sub: "ATH " + usd(ath) + " am " + dDE(athD) + " · frühere Böden: −77 bis −86 %"});
  const today = dayMs(P.days[last]);
  const hs = HALVINGS.map(dayMs);
  let hi = hs.findIndex(t => t > today) - 1; if(hi < 0) hi = hs.length - 1;
  const since = Math.round((today - hs[hi]) / 864e5), until = Math.round((hs[hi + 1] - today) / 864e5);
  info.push({name: "Tage seit dem Halving", value: since.toLocaleString("de-DE"),
    sub: `Halving ${dDE(HALVINGS[hi])} · nächstes ca. ${dDE(HALVINGS[hi + 1])} (in ${until} Tagen) · `
      + "Tops bisher ca. 370–550 Tage nach dem Halving, Böden ca. 780–920 Tage danach",
    phase: since < 370 ? "Aufwärtsphase" : since < 550 ? "historisches Top-Fenster" : since < 780 ? "Abwärtsphase" : since < 940 ? "historisches Boden-Fenster" : "Erholung vor dem Halving"});
  if(der && der.oi != null) info.push({name: "Open Interest (OKX, BTC)", value: "$" + fmt(der.oi / 1e9, 2) + " Mrd.",
    sub: "30 Tage: " + (der.oiChg >= 0 ? "+" : "") + fmt(der.oiChg, 1) + " %"});
  if(der && der.ls != null) info.push({name: "Long/Short-Verhältnis (Konten)", value: fmt(der.ls, 2),
    sub: der.ls > 1 ? "mehr Konten long als short" : "mehr Konten short als long"});

  return {ind, info, last};
}

function composite(ind, i){
  const s = ind.map(o => i == null ? o.score : (o.scoreAt ? o.scoreAt(i) : null)).filter(v => v != null);
  return s.length ? {score: s.reduce((a, b) => a + b, 0) / s.length, n: s.length} : null;
}

const ZONES = [
  [20, "Boden-Zone", "Historisch eine der günstigsten Phasen im Zyklus."],
  [40, "Günstig", "Unterdurchschnittlich bewertet – eher Akkumulations-Phase."],
  [60, "Neutral", "Weder Boden noch Top – mittlere Phase im Zyklus."],
  [80, "Heiß", "Überdurchschnittlich bewertet – Gewinnmitnahmen gewinnen an Bedeutung."],
  [101, "Top-Zone", "Historisch nahe an früheren Zyklus-Tops."],
];
const zoneOf = s => ZONES.find(z => s < z[0]);
const colorOf = s => s < 20 ? "var(--up)" : s < 40 ? "color-mix(in srgb,var(--up) 60%,var(--a22))"
  : s < 60 ? "var(--a22)" : s < 80 ? "color-mix(in srgb,var(--a22) 50%,var(--down))" : "var(--down)";
function rgbOf(s){            // feste Farben fuer den Verlauf (SVG-Segmente)
  const st = [[0, [24, 185, 138]], [50, [224, 180, 78]], [100, [225, 74, 66]]];
  const k = s <= 50 ? 0 : 1, a = st[k], b = st[k + 1], t = (s - a[0]) / (b[0] - a[0]);
  return "rgb(" + a[1].map((c, j) => Math.round(c + (b[1][j] - c) * t)).join(",") + ")";
}

/* ---------- Darstellung ---------- */

const CSS = `
.zk-hero{padding:18px 20px 16px;text-align:center}
.zk-gauge{width:100%;max-width:300px;display:block;margin:0 auto}
.zk-score{font-family:var(--mono);font-size:40px;font-weight:600;line-height:1;margin-top:6px}
.zk-zone{font-size:17px;font-weight:600;margin-top:8px}
.zk-zt{font-size:13px;color:var(--dim);margin:4px auto 0;max-width:320px}
.zk-kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:14px}
.zk-kpis div{background:var(--panel-2);border-radius:10px;padding:8px 6px}
.zk-kpis span{display:block;font-size:10.5px;color:var(--faint);text-transform:uppercase;letter-spacing:.05em}
.zk-kpis b{display:block;font-family:var(--mono);font-size:14px;margin-top:3px;white-space:nowrap}
.zk-row{padding:13px 20px;border-top:1px solid var(--line)}
.zk-row:first-child{border-top:none}
.zk-h{display:flex;justify-content:space-between;gap:10px;align-items:baseline}
.zk-h b{font-size:14px;font-weight:600}
.zk-h .v{font-family:var(--mono);font-size:13.5px;white-space:nowrap}
.zk-bar{position:relative;height:8px;border-radius:5px;margin:9px 0 6px;
  background:linear-gradient(90deg,var(--up),var(--a22) 50%,var(--down));opacity:.85}
.zk-bar i{position:absolute;top:-4px;width:4px;height:16px;border-radius:2px;background:var(--fg);
  box-shadow:0 0 0 2px var(--panel);transform:translateX(-2px)}
.zk-sub{display:flex;justify-content:space-between;gap:8px;font-size:11.5px;color:var(--faint)}
.zk-pill{display:inline-block;font-size:11px;font-weight:600;padding:2px 8px;border-radius:999px;margin-left:6px;vertical-align:1px}
.zk-row details{margin-top:6px}
.zk-row summary{font-size:12px;color:var(--a20);cursor:pointer;list-style:none}
.zk-row summary::-webkit-details-marker{display:none}
.zk-row details p{font-size:12.5px;color:var(--dim);margin:6px 0 0;line-height:1.45}
.zk-ex{font-size:11.5px;color:var(--dim);margin-top:4px}
.zk-chart{padding:12px 12px 8px}
.zk-chart svg{width:100%;display:block}
.zk-leg{display:flex;justify-content:space-between;font-size:11px;color:var(--faint);padding:2px 8px 6px}
.zk-tabs{display:flex;gap:6px;padding:12px 20px 0}
.zk-tabs button{font:inherit;font-size:12px;padding:5px 11px;border-radius:999px;border:1px solid var(--line);
  background:transparent;color:var(--dim);cursor:pointer}
.zk-tabs button[aria-pressed="true"]{background:var(--raise);color:var(--fg);border-color:var(--a20)}
.zk-src{font-size:11.5px;color:var(--faint);padding:4px 4px 0;line-height:1.5}
.zk-err{font-size:12px;color:var(--a22);padding:10px 20px 0}
.zk-refresh{font:inherit;font-size:12.5px;color:var(--a20);background:none;border:1px solid var(--line);
  border-radius:10px;padding:7px 12px;margin-top:12px;cursor:pointer}
`;

let STATE = null, LOADING = null, RANGE = "4y";

function gaugeSvg(s){
  // Halbkreis 0..100, links gruen (Boden), rechts rot (Top)
  const cx = 150, cy = 140, r = 112;
  const pt = (v, rr = r) => { const a = Math.PI * (1 - v / 100); return [cx + rr * Math.cos(a), cy - rr * Math.sin(a)]; };
  let segs = "";
  for(let v = 0; v < 100; v += 2){
    const [x1, y1] = pt(v), [x2, y2] = pt(v + 2.2);
    segs += `<path d="M${x1.toFixed(1)} ${y1.toFixed(1)} A${r} ${r} 0 0 1 ${x2.toFixed(1)} ${y2.toFixed(1)}" stroke="${rgbOf(v + 1)}" stroke-width="18" fill="none"/>`;
  }
  const [nx, ny] = pt(s, r - 26);
  const ticks = [0, 20, 40, 60, 80, 100].map(v => { const [a, b] = pt(v, r + 16); return `<text x="${a.toFixed(1)}" y="${(b + 4).toFixed(1)}" font-size="11" text-anchor="middle" fill="var(--faint)">${v}</text>`; }).join("");
  return `<svg class="zk-gauge" viewBox="0 0 300 170" role="img" aria-label="Zyklus-Score ${Math.round(s)} von 100">
    ${segs}${ticks}
    <line x1="${cx}" y1="${cy}" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="var(--fg)" stroke-width="4" stroke-linecap="round"/>
    <circle cx="${cx}" cy="${cy}" r="7" fill="var(--fg)"/>
    <text x="22" y="166" font-size="11" fill="var(--faint)">Boden</text>
    <text x="278" y="166" font-size="11" text-anchor="end" fill="var(--faint)">Top</text></svg>`;
}

function historySvg(S){
  const P = S.P, n = P.p.length;
  const span = {"1y": 365, "4y": 1461, "8y": 2922, "all": n}[RANGE] || 1461;
  const from = Math.max(0, n - span);
  const step = Math.max(1, Math.round((n - from) / 260));
  const pts = [];
  for(let i = from; i < n; i += step) pts.push(i);
  if(pts[pts.length - 1] !== n - 1) pts.push(n - 1);
  const sc = pts.map(i => { const c = composite(S.B.ind, i); return c ? c.score : null; });
  const pr = pts.map(i => P.p[i]);
  const W = 340, H1 = 170, H2 = 70, pad = 6;
  const lmin = Math.log(Math.min(...pr)), lmax = Math.log(Math.max(...pr));
  const X = k => pad + k / (pts.length - 1) * (W - 2 * pad);
  const Y = v => pad + (1 - (Math.log(v) - lmin) / (lmax - lmin || 1)) * (H1 - 2 * pad);
  const Y2 = v => H1 + 14 + (1 - v / 100) * H2;
  let segs = "", line2 = "";
  for(let k = 1; k < pts.length; k++){
    const s = sc[k] == null ? null : sc[k];
    segs += `<line x1="${X(k - 1).toFixed(1)}" y1="${Y(pr[k - 1]).toFixed(1)}" x2="${X(k).toFixed(1)}" y2="${Y(pr[k]).toFixed(1)}" stroke="${s == null ? "var(--neutral)" : rgbOf(s)}" stroke-width="2.2" stroke-linecap="round"/>`;
  }
  sc.forEach((s, k) => { if(s != null) line2 += (line2 ? "L" : "M") + X(k).toFixed(1) + " " + Y2(s).toFixed(1); });
  // Jahresmarken
  let years = "", lastY = null;
  pts.forEach((i, k) => { const y = P.days[i].slice(0, 4); if(y !== lastY && P.days[i].slice(5, 7) === "01"){ lastY = y;
    years += `<line x1="${X(k).toFixed(1)}" y1="${pad}" x2="${X(k).toFixed(1)}" y2="${H1 + 14 + H2}" stroke="var(--line)" stroke-width="1"/>
      <text x="${(X(k) + 3).toFixed(1)}" y="${H1 + 10}" font-size="10" fill="var(--faint)">${y}</text>`; } });
  const band = (a, b, col) => `<rect x="${pad}" y="${Y2(b).toFixed(1)}" width="${W - 2 * pad}" height="${(Y2(a) - Y2(b)).toFixed(1)}" fill="${col}" opacity=".12"/>`;
  return `<svg viewBox="0 0 ${W} ${H1 + 20 + H2}" role="img" aria-label="Bitcoin-Kurs und Zyklus-Score im Verlauf">
    ${years}${band(0, 20, "rgb(24,185,138)")}${band(80, 100, "rgb(225,74,66)")}
    ${segs}
    <path d="${line2}" fill="none" stroke="var(--a20)" stroke-width="1.6"/>
    <text x="${W - pad}" y="${pad + 10}" font-size="10" text-anchor="end" fill="var(--faint)">${usd(Math.max(...pr))}</text>
    <text x="${W - pad}" y="${H1 - 2}" font-size="10" text-anchor="end" fill="var(--faint)">${usd(Math.min(...pr))}</text>
    <text x="${pad + 2}" y="${Y2(100) + 9}" font-size="9.5" fill="var(--faint)">Score 100</text>
    <text x="${pad + 2}" y="${Y2(0) - 3}" font-size="9.5" fill="var(--faint)">0</text></svg>`;
}

function pill(s){
  const z = zoneOf(s);
  return `<span class="zk-pill" style="background:color-mix(in srgb, ${colorOf(s)} 20%, transparent);color:${colorOf(s)}">${z[1]}</span>`;
}

function rowHtml(o){
  const s = o.score;
  return `<div class="zk-row">
    <div class="zk-h"><b>${esc(o.name)}${s != null ? pill(s) : ""}</b><span class="v">${o.value == null ? "–" : o.fmt(o.value)}</span></div>
    ${s != null ? `<div class="zk-bar"><i style="left:${s.toFixed(1)}%"></i></div>` : ""}
    <div class="zk-sub"><span>Boden ${esc(o.loT)}</span><span>Top ${esc(o.hiT)}</span></div>
    ${o.extra && o.extra() ? `<div class="zk-ex">${esc(o.extra())}</div>` : ""}
    <details><summary>Was bedeutet das?</summary><p>${esc(o.info)}</p></details></div>`;
}

function html(S){
  const B = S.B, c = composite(B.ind);
  if(!c) return `<div class="card"><div class="zk-err">Keine Indikatoren verfügbar.</div></div>`;
  const z = zoneOf(c.score);
  const tops = B.ind.filter(o => o.score != null && o.score >= 100).length;
  const bots = B.ind.filter(o => o.score != null && o.score <= 0).length;
  const P = S.P, price = P.p[P.p.length - 1];
  const prevIdx = Math.max(0, P.p.length - 31);
  const common = B.ind.filter(o => o.score != null && o.scoreAt && o.scoreAt(prevIdx) != null);
  const prev = composite(common, prevIdx);
  const currentComparable = composite(common);
  const grp = (g, title) => {
    const list = B.ind.filter(o => o.g === g);
    return list.length ? `<div class="sect">${title}</div><div class="card">${list.map(rowHtml).join("")}</div>` : "";
  };
  return `
  <div class="card zk-hero">
    ${gaugeSvg(c.score)}
    <div class="zk-score" style="color:${colorOf(c.score)}">${Math.round(c.score)}</div>
    <div class="zk-zone">${z[1]}</div>
    <div class="zk-zt">${z[2]}</div>
    <div class="zk-kpis">
      <div><span>BTC</span><b>${usd(price)}</b></div>
      <div><span>30 Tage (gleiche Indikatoren)</span><b>${prev && currentComparable ? Math.round(prev.score) + " → " + Math.round(currentComparable.score) : "–"}</b></div>
      <div><span>Boden / Top</span><b><em style="font-style:normal;color:var(--up)">${bots}</em> / <em style="font-style:normal;color:var(--down)">${tops}</em></b></div>
    </div>
    <div class="zk-zt" style="margin-top:10px">${c.n} von 14 Indikatoren · ${bots} an der Boden-Schwelle, ${tops} an der Top-Schwelle</div>
    <button class="zk-refresh" id="zkRefresh">Aktualisieren</button>
  </div>
  ${S.errors.length ? `<div class="zk-err">${S.errors.map(esc).join("<br>")}</div>` : ""}
  <div class="sect">Verlauf: Kurs eingefärbt nach Score</div>
  <div class="card">
    <div class="zk-tabs">${[["1y", "1 J"], ["4y", "4 J"], ["8y", "8 J"], ["all", "Alles"]].map(([k, l]) =>
      `<button data-zr="${k}" aria-pressed="${RANGE === k}">${l}</button>`).join("")}</div>
    <div class="zk-chart">${historySvg(S)}</div>
    <div class="zk-leg"><span style="color:rgb(24,185,138)">● Boden</span><span style="color:rgb(224,180,78)">● neutral</span><span style="color:rgb(225,74,66)">● Top</span><span style="color:var(--a20)">— Score</span></div>
    <div class="note" style="padding:0 20px 14px">Der Verlauf rechnet mit allen Indikatoren, für die es Historie gibt (On-Chain-Daten der kostenlosen Quelle: letzte 4 Jahre, Funding nur aktuell). Die Zusammensetzung ändert sich: historische Scores sind deshalb nicht direkt mit dem heutigen Gesamtscore vergleichbar.</div>
  </div>
  ${grp("chain", "On-Chain-Bewertung")}
  ${grp("ma", "Gleitende Durchschnitte und Modelle")}
  ${grp("sent", "Stimmung und Derivate")}
  <div class="sect">Zyklus-Timing und Markt</div>
  <div class="card">${B.info.map(o => `<div class="zk-row"><div class="zk-h"><b>${esc(o.name)}${o.phase ? `<span class="zk-pill" style="background:var(--raise);color:var(--dim)">${esc(o.phase)}</span>` : ""}</b><span class="v">${esc(o.value)}</span></div>
    <div class="zk-ex">${esc(o.sub)}</div></div>`).join("")}</div>
  <div class="zk-src">Stand Kurs: ${dDE(P.days[P.days.length - 1])} · Quellen: Kurs-Historie ${P.src === "OKX" ? "OKX" : esc(P.src || "–") + " und OKX"}, On-Chain BGeometrics (einmal täglich geladen), Fear &amp; Greed alternative.me, Funding/Open Interest OKX.<br>
  Score = Mittelwert aller Indikatoren, je Indikator 0 an der historischen Boden-Schwelle und 100 an der Top-Schwelle. Frühere Zyklen sind keine Garantie – die Tops wurden von Zyklus zu Zyklus flacher. Keine Anlageberatung.</div>`;
}

async function load(force){
  const errors = [];
  const P = await loadPrices(force);
  const bg = {};
  await Promise.all(BG_EPS.map(async ep => {
    try{ bg[ep] = await loadBgeo(ep); if(bg[ep].stale) errors.push("On-Chain (" + ep + "): Stand vom " + new Date(bg[ep].at).toLocaleDateString("de-DE")); }
    catch(e){ errors.push("On-Chain-Wert „" + ep + "“ gerade nicht abrufbar."); }
  }));
  let fng = null;
  try{ fng = await loadFng(); }catch(e){ errors.push("Fear & Greed gerade nicht abrufbar."); }
  let der = {};
  try{ der = await loadDeriv(); }catch(e){}
  if(der.funding == null) errors.push("Funding-Rate von OKX gerade nicht abrufbar.");
  return {P, B: build(P, bg, fng, der), errors};
}

function wire(el){
  el.querySelectorAll("[data-zr]").forEach(b => b.onclick = () => { RANGE = b.dataset.zr; draw(el); });
  const r = el.querySelector("#zkRefresh");
  if(r) r.onclick = () => { // On-Chain bleibt im Tages-Cache (Free-Plan: 15 Abrufe/Tag)
    try{ localStorage.removeItem(LS + "deriv"); localStorage.removeItem(LS + "fng"); }catch(e){}
    STATE = null; render(el, true);
  };
}
function draw(el){ el.innerHTML = html(STATE); wire(el); }

function render(el, force){
  if(!document.getElementById("zk-css")){
    const st = document.createElement("style"); st.id = "zk-css"; st.textContent = CSS;
    document.head.appendChild(st);
  }
  if(STATE && !force){ draw(el); return; }
  el.innerHTML = `<div class="card"><div class="zk-hero"><div class="zk-zt">Lade Kurs-Historie und Indikatoren …</div></div></div>`;
  if(!LOADING) LOADING = load(force).then(s => { STATE = s; }).finally(() => { LOADING = null; });
  LOADING.then(() => { if(el.isConnected) draw(el); })
    .catch(e => { if(el.isConnected) el.innerHTML = `<div class="card"><div class="zk-err" style="padding:16px 20px">${esc(e.message || e)} – bitte Internetverbindung prüfen und erneut öffnen.</div></div>`; });
}

window.Zyklus = {render, _build: build, _composite: composite};
})();
