"""Offline UI smoke test (Chromium; actual HTML and backend-derived synthetic data).

Pyodide runtime is replaced with an API bridge fixture, not the UI.
No user data, network requests or real market prices. Run from repo:
    python3 tests/test_midnight_ui.py
Optional screenshot output directory: UI_SCREENSHOTS=/path
"""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys
from decimal import Decimal
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py"))
import ledger as L
import webapi as W
import okx_import as I

async def rate(asset, day):
    return Decimal({"EUR":"1", "USDC":"0.92", "BTC":"85000", "ETH":"3100"}.get(asset,"1"))

async def fixture():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    L.init_db(c)
    W.seed_demo(c)
    I.import_wallet_lots(c, "Datum,Asset,Menge,EUR-Kosten,Herkunft\n2024-01-02,BTC,0.65,29000,Test\n2024-01-02,ETH,7,13000,Test\n", "synthetic.csv")
    positions = [{"instrument":"BTC-USDC-SWAP","base":"BTC","side":"long",
                  "settle_ccy":"USDC","size":"0.1","contracts":"10","avg_entry":"72000",
                  "margin_balance":"3000","funding":"-1.85","as_of":"2026-12-17"},
                 {"instrument":"ETH-USDC-SWAP","base":"ETH","side":"short",
                  "settle_ccy":"USDC","size":"3","contracts":"30","avg_entry":"3200",
                  "margin_balance":"1200","funding":"-0.8","as_of":"2026-12-17"}]
    W.set_state(c, "positions", positions)
    W.MK.eur_rate_on = rate
    data = {}
    for url in ("/api/state","/api/portfolio","/api/fees","/api/tax","/api/funding",
                "/api/checks","/api/journal","/api/losscarry","/api/transactions?limit=5",
                "/api/transactions?bucket=unknown&limit=200","/api/transactions?limit=60&offset=0",
                "/api/transactions?offset=0&limit=60"):
        u = urlsplit(url)
        data[url] = json.loads(W._dump(await W._route_get(u.path,u.query,c)))
    data["/api/market"] = {"positions":[
        {"markPrice":"85000","unrealizedPnl":"1300","liquidationPrice":"48000","liquidationBasis":"Test"},
        {"markPrice":"3100","unrealizedPnl":"300","liquidationPrice":"3900","liquidationBasis":"Test"}]}
    c.close()
    return data

async def main():
    data = await fixture()
    bridge = "const DATA="+json.dumps(data,ensure_ascii=False)+""";
    window.loadPyodide = async () => ({
      FS:{mkdirTree(){}, mount(){}, filesystems:{IDBFS:{}}, syncfs(_x,cb){cb(null)},writeFile(){}},
      runPythonAsync:async()=>{},
      globals:{get:()=>({dispatch:(m,p)=>JSON.stringify(m==='GET' ? (DATA[p] ?? (p.startsWith('/api/transactions?') ? DATA['/api/transactions?limit=5'] : {__error__:'Unbekannte Test-Route: '+p})) : {__error__:'Nur Lesen im UI-Test'})})}
    });
    """
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"),args=["--no-sandbox"])
        for width in (320,360,390,768,1280):
            ctx = await browser.new_context(viewport={"width":width,"height":844},is_mobile=width<721,has_touch=width<721,device_scale_factor=1,service_workers="block")
            page = await ctx.new_page()
            errors=[]
            page.on("pageerror",lambda e: errors.append(str(e)))
            async def route(r):
                u=urlsplit(r.request.url)
                if u.hostname!="tracker.test":
                    return await r.abort()
                rel=u.path.lstrip("/") or "index.html"
                if rel=="pyodide/pyodide.js":
                    return await r.fulfill(body=bridge,content_type="application/javascript")
                path=ROOT/rel
                if path.is_file():
                    return await r.fulfill(path=path)
                await r.fulfill(status=404,body="not found")
            await page.route("**/*",route)
            await page.goto("http://tracker.test/index.html")
            await page.wait_for_selector(".pos-preview")
            await page.wait_for_function("document.querySelector('.tile-v') && document.querySelector('.hero-v').textContent.includes('€')")
            async def fit(name):
                size=await page.evaluate("[document.documentElement.scrollWidth,innerWidth]")
                assert size[0] <= size[1]+1, (width,name,size)
                assert not errors, (width,name,errors)
            await fit("dash")
            assert await page.locator(".dash-review").count()==1
            assert await page.locator(".pos-preview").count()==2
            assert await page.locator(".premium-metric").count()==2
            await page.locator("#allocationDetails summary").click()
            assert await page.locator("#allocationDetails").evaluate("el=>el.open")
            await page.locator("#allocationDetails summary").click()
            assert await page.locator(".appnav-btn[data-dest=dash]").get_attribute("aria-current")=="page"
            expected="fixed" if width<721 else "sticky"
            assert await page.locator(".appnav").evaluate("el=>getComputedStyle(el).position")==expected
            shots=os.environ.get("UI_SCREENSHOTS")
            if shots and width in (390,1280):
                await page.screenshot(path=str(Path(shots)/f"midnight-{width}.png"))
            await page.locator(".pos-preview").first.click()
            assert await page.locator("#pageName").inner_text()=="Positionen"
            await page.wait_for_selector(".liq")
            await fit("positions")
            await page.locator(".appnav-btn[data-dest=tax]").click()
            await page.wait_for_selector(".taxcard")
            await fit("tax")
            await page.locator(".taxcard[data-b=par20]").click()
            await page.wait_for_selector("#taxDetail:not(.hidden)")
            await page.locator("#taxDetailClose").click()
            await page.locator("#menuBtn").click()
            assert await page.locator(".wrap").evaluate("el=>el.inert")
            assert await page.locator("#menuBtn").get_attribute("aria-expanded")=="true"
            await page.locator(".tab[data-tab=review]").click()
            assert not await page.locator(".wrap").evaluate("el=>el.inert")
            await page.wait_for_selector("#reviewCard .rvrow")
            await fit("review")
            assert await page.locator("#menuBtn").evaluate("el=>el.classList.contains('is-current')")
            for tab, selector in (("journal","#jrn"),("tx","#panel .filters"),("import","#dropLots")):
                await page.locator("#menuBtn").click()
                await page.locator(f".tab[data-tab={tab}]").click()
                await page.wait_for_selector(selector)
                await fit(tab)
            await page.locator("#menuBtn").click()
            await page.keyboard.press("Escape")
            assert await page.locator("#menuOverlay").evaluate("el=>el.classList.contains('hidden')")
            assert await page.locator("#menuBtn").evaluate("el=>document.activeElement===el")
            await page.locator(".appnav-btn[data-dest=cycle]").click()
            await page.wait_for_selector("#zkRoot")
            await fit("cycle")
            await page.locator(".appnav-btn[data-dest=dash]").click()
            await page.locator("#themeToggle button[data-t=light]").click()
            assert await page.locator("html").get_attribute("data-theme")=="light"
            assert await page.locator("#themeToggle button[data-t=light]").get_attribute("aria-pressed")=="true"
            await fit("light")
            if shots and width==390:
                await page.screenshot(path=str(Path(shots)/"midnight-light-390.png"))
            await page.reload()
            await page.wait_for_selector(".pos-preview")
            assert await page.locator("html").get_attribute("data-theme")=="light"
            await fit("reload")
            await ctx.close()
            print(f"OK: {width}px · Navigation, Menü, Steuerdetail, Positionen, Prüfung, Import, Hellmodus")
        await browser.close()

if __name__=="__main__":
    asyncio.run(main())
