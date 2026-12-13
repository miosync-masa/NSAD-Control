// Run against a fresh, dedicated P2 server with the tagged catalogue installed.
const puppeteer = require(process.env.QA_PUPPETEER || "puppeteer");
const assert = require("node:assert/strict");
const fs = require("node:fs");
async function main(url) {
  const browser = await puppeteer.launch({executablePath:process.env.QA_CHROMIUM, headless:true,
    args:process.env.QA_NO_SANDBOX === "1" ? ["--no-sandbox"] : []});
  try {
    async function api(action, body) {
      const res = await fetch(url + "/api/session" + action, body === undefined ? {} :
        {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      assert.ok(res.ok);
      return res.json();
    }
    const page = await browser.newPage();
    await page.setViewport({width:1920,height:1080});
    const errors = [];
    page.on("pageerror", e=>errors.push(String(e)));
    const cdp = await page.createCDPSession();
    await cdp.send("Network.enable");
    let cursor=0, bytes=0;
    cdp.on("Network.webSocketFrameReceived", ({response})=>{
      const m=JSON.parse(response.payloadData);
      bytes+=Buffer.byteLength(response.payloadData);
      if(m.type==="records"){
        assert.equal(m.start,cursor);
        for(const row of m.records) assert.equal(row.row,cursor++);
      }
    });
    await api("/start",{scenario:"replay-m_384-longest"});
    const meta=await api("/meta");
    const samples=[];
    await page.goto(url);
    for(const head of [0,1000,5000,10000,17166,25000,34333,34334]){
      if(head===34334) await api("/play",{speed:0});
      else if(head) await api("/seek",{row:head});
      await page.waitForFunction(n=>document.querySelector(".notice-line")?.textContent.includes("受信行 "+n)
        && document.querySelector(".kv-grid"),{timeout:120000},head);
      await cdp.send("HeapProfiler.collectGarbage");
      const m=await page.metrics();
      const status=await api("");
      assert.equal(status.session.head,head);
      assert.equal(cursor,head);
      const rss=fs.readFileSync("/proc/"+status.server.pid+"/status","utf8").match(/VmRSS:\s+(\d+)/);
      samples.push({head,heap:m.JSHeapUsedSize,nodes:m.Nodes,rss_KiB:Number(rss[1]),bytes});
    }
    cursor=0; bytes=0;
    await page.reload();
    await page.waitForFunction(()=>document.querySelector(".notice-line")?.textContent.includes("受信行 34334"),{timeout:120000});
    assert.equal(cursor,34334);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({browser:await browser.version(),routes:Object.values(meta.integrity).map(v=>v.execution_path),
      samples,reload_bytes:bytes,errors}));
  } finally {await browser.close();}
}
main(process.argv[2]).catch(e=>{console.error(e);process.exitCode=1;});
