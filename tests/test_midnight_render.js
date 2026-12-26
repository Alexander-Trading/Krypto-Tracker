/* Offline render regression test for the Midnight Premium dashboard.
 * No browser or user data needed. Evaluates the actual app's inline functions.
 * Run with: node tests/test_midnight_render.js
 */
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname,"..","index.html"),"utf8");
const script = source.match(/<script>\s*const \$ = [\s\S]+?<\/script>/)[0].replace(/^<script>|<\/script>$/g,"");
const element = {setAttribute(){},addEventListener(){},classList:{toggle(){}}};
const context = vm.createContext({
  document:{querySelector(){return element},querySelectorAll(){return []},documentElement:element,addEventListener(){}},
  window:{},localStorage:{getItem(){return "dark"},setItem(){}},
  location:{href:"https://tracker.test"},URL,console,
  fetch:async()=>{throw Error("offline test")}
});
vm.runInContext(script,context);
const result = vm.runInContext(`
  STATE={hasData:true,unknown:2,bucketTotals:{neutral:3},positions:[
    {instrument:"BTC-USDC-SWAP",base:"BTC",side:"long",settle_ccy:"USDC",margin_balance:"2000",size:"0.1",
     contracts:"10",avg_entry:"70000",funding:"-12",as_of:"2026-12-17"}
  ]};
  PF={totalEur:"82000",depositedEur:"70000",asOf:"2026-12-18",holdings:[
    {asset:"BTC",eur:"44000",rate:"80000"},
    {asset:"ETH",eur:"20000",rate:"3000"},
    {asset:"USDC",eur:"16000",rate:"1",locked:"2000"},
    {asset:"ADA",eur:"2000",rate:"1"}
  ],wallet:{resultEur:"4000"}};
  MARKET=[{markPrice:"85000",unrealizedPnl:"1500",liquidationPrice:"44000"}];
  TAXR={years:[{year:2026,par20:{result:"3000"},par23:{gain:"5000"}}]};
  const filled = dash();
  const position = posCard(STATE.positions[0],MARKET[0]);
  const shortPosition = posCard({...STATE.positions[0],side:"short"}, {markPrice:"100",liquidationPrice:"125"});
  const liqRange = posCard(STATE.positions[0],{liquidationRange:["43000","45000"]});
  const liqMissing = posCard(STATE.positions[0],null);
  const liqZero = posCard(STATE.positions[0],{liquidationPrice:"0"});
  const liqError = posCard(STATE.positions[0],{error:"offline",liquidationPrice:"44000"});
  const liqInvalid = posCard(STATE.positions[0],{liquidationPrice:"NaN",liquidationRange:[null,"45000"]});
  PF.blocked=true; PF.missingRates=["TEST-COIN"];
  const blocked = dash();
  PF.blocked=false; MARKET=null;
  const unavailable=dash();
  STATE.hasData=false; const empty=dash();
  ({filled,position,shortPosition,liqRange,liqMissing,liqZero,liqError,liqInvalid,blocked,unavailable,empty})
`,context);
assert.match(result.filled,/class="hero premium-hero"/);
assert.match(result.filled,/83\.500,00 €/);
assert.match(result.filled,/\+13\.500,00 €/);
assert.match(result.filled,/70\.000,00 € eingezahlt/);
assert.match(result.filled,/\+8\.000,00 €/);
assert.match(result.filled,/\+5\.500,00 €/);
assert.equal((result.filled.match(/class="tile premium-metric"/g)||[]).length,2);
assert.equal((result.filled.match(/class="alloc-chip"/g)||[]).length,3);
assert.match(result.filled,/Weitere/);
assert.match(result.filled,/class="lname">ADA/);
assert.match(result.filled,/Bestände im Detail/);
assert.match(result.filled,/Ergebnis im Detail/);
assert.match(result.filled,/BTC-USDC-SWAP/);
assert.match(result.filled,/\+1\.500,00 USDC/);
assert.match(result.filled,/2 Buchungen zu prüfen/);
assert.match(result.position,/class="position-big up">\+1\.500,00 USDC/);
assert.match(result.position,/\+75,00 % auf Margin/);
const stats = html => [...html.matchAll(/class="stat"><div class="tile-k">([^<]+)<\/div>\s*<div class="tile-v [^"]*">([^<]+)<\/div>(?:<div class="tile-s">([^<]+)<\/div>)?/g)];
assert.deepEqual(stats(result.position).map(m=>m[1]),["Größe","Ø Einstieg","Mark-Preis","Margin","Liquidationspreis","Effektiver Hebel"]);
const liqTile = html => stats(html).find(m=>m[1]==="Liquidationspreis").slice(2,4);
assert.deepEqual(liqTile(result.position),["44.000,00 USD","Berechnet (Näherung)"]);
assert.deepEqual(liqTile(result.liqRange),["43.000,00 – 45.000,00 USD","Geschätzte Spanne"]);
assert.deepEqual(liqTile(result.liqZero),["0,00 USD","Kein positiver Preis (Näherung)"]);
for (const html of [result.liqMissing,result.liqError,result.liqInvalid]) assert.deepEqual(liqTile(html),["–","Nicht berechenbar"]);
assert.match(result.position,/Liquidation/);
assert.match(result.shortPosition,/class="liqbig">25,00 %/);
assert.doesNotMatch(result.shortPosition,/class="liqbig">-25,00 %/);
assert.match(result.position,/data-margin-adjust="BTC-USDC-SWAP"/);
assert.match(result.blocked,/Portfolio-Bewertung unvollständig/);
assert.match(result.blocked,/TEST-COIN/);
assert.doesNotMatch(result.blocked,/class="delta-line/);
assert.match(result.unavailable,/Kurs fehlt/);
assert.match(result.empty,/Noch keine Buchungen importiert/);
assert.doesNotMatch(result.empty,/83\.500,00/);
console.log("MIDNIGHT RENDER TESTS OK: Portfolio, Kennzahlen, Gruppierung, Position, Warnung, leere Datenbank");
