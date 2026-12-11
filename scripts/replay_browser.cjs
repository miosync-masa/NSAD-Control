/* Capture the selected local deployment in the live UI and count WS delivery at MAX. */
const fs = require("node:fs/promises");
const path = require("node:path");
const assert = require("node:assert/strict");
const puppeteer = require(process.env.QA_PUPPETEER || "puppeteer");

async function main(url, scenario, out) {
  if (!url || !scenario || !out) throw Error("usage: node scripts/replay_browser.cjs URL SOURCE_ID NEW_OUTPUT_DIRECTORY");
  const browser = await puppeteer.launch({executablePath:process.env.QA_CHROMIUM, headless:true,
    args:process.env.QA_NO_SANDBOX === "1" ? ["--no-sandbox"] : []});
  try {
    await fs.mkdir(out);
    const api = async (route, body) => {
      const res = await fetch(url + "/api/" + route, body === undefined ? {} :
        {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      if (!res.ok) throw Error(route + " " + res.status);
      return res.json();
    };
    await api("session/start", {scenario});
    const meta = await api("session/meta");
    const real = meta.scenario.origin === "real";
    const page = await browser.newPage();
    const cdp = await page.createCDPSession();
    await cdp.send("Network.enable");
    let rows = 0;
    const errors = [];
    page.on("pageerror", e => errors.push(String(e)));
    cdp.on("Network.webSocketFrameReceived", ({response}) => {
      const m = JSON.parse(response.payloadData);
      if (m.type === "records") {
        if (m.start !== rows || m.records.some((r,i) => r.row !== rows+i)) errors.push("out of order WS batch " + m.start);
        rows += m.records.length;
      }
    });
    await page.setViewport({width:1920,height:1080});
    await page.goto(url);
    await page.waitForFunction(id => document.querySelector(".kv-grid") && document.body.innerText.includes(id), {}, meta.stream_id);
    assert.equal(await page.$eval("table.compare th:nth-child(2)", el => el.textContent),
      `CORE (K=${meta.boundaries.core.regimes})`, "Panel D must show the deployed Core regime count");
    const before = await page.metrics();
    await api("session/play", {speed:0});
    const deadline = Date.now()+3600000;
    while (rows < meta.scenario.rows+1 && Date.now()<deadline) await new Promise(resolve => setTimeout(resolve,100));
    assert.equal(rows, meta.scenario.rows+1);
    // The terminal record contains only flush events. LIVE shows the final measurement.
    await page.waitForFunction(n => document.querySelector(".clockbox > div:nth-child(2)")
      ?.textContent.trim() === `ROW ${n - 1} / ${n}`, {}, meta.scenario.rows);
    if (real) assert.ok((await page.$eval(".mode-badges", el => el.innerText)).includes("REAL DATA REPLAY"));
    for (const width of [1920,1280]) {
      await page.setViewport({width,height:1080});
      await page.screenshot({path:path.join(out,(real ? "recorded" : "fixture") + "-" + width + ".png"),fullPage:true});
    }
    assert.deepEqual(errors,[]);
    const after = await page.metrics();
    await fs.writeFile(path.join(out,"browser.json"),JSON.stringify({
      origin:meta.scenario.origin,source:meta.scenario.source,rows,errors, before,after,
      browser:await browser.version(),widths:[1920,1280]},null,2));
  } finally { await browser.close(); }
}
main(...process.argv.slice(2)).catch(err => {console.error(err); process.exitCode=1;});
