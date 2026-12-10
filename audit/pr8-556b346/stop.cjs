const assert = require("node:assert/strict");
const puppeteer = require(process.env.QA_PUPPETEER || "puppeteer");

async function main() {
  const [base, status, reason, screenshot] = process.argv.slice(2);
  const browser = await puppeteer.launch({
    executablePath: process.env.QA_CHROMIUM || "/usr/bin/chromium",
    headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage"],
  });
  try {
    const page = await browser.newPage();
    const errors = [];
    const outboundPosts = [];
    page.on("pageerror", err => errors.push(String(err)));
    page.on("request", req => { if (req.method() === "POST") outboundPosts.push(req.url()); });
    await page.setViewport({ width: 1280, height: 900 });
    await page.goto(base, { waitUntil: "networkidle2" });
    await page.waitForSelector(".revision-banner", { visible: true });
    await page.waitForFunction(() => document.querySelectorAll(".checkpoints button").length >= 4);
    const visible = await page.evaluate(() => {
      const banner = document.querySelector(".revision-banner");
      const locked = [...document.querySelectorAll(".controls button, .controls select")]
        .filter(x => x.tagName === "SELECT" || /開始 START|再生|一時停止|^×|^MAX$|通信途絶 模擬|通信 復旧|チェックポイント保存|バックエンド再起動|シーク/.test(x.textContent.trim()));
      const restore = [...document.querySelectorAll(".checkpoints button")]
        .filter(x => x.textContent.trim() === "復元");
      for (const control of [...locked, ...restore]) control.click();
      return {
        banner: banner.textContent.trim(),
        role: banner.getAttribute("role"),
        integrity: document.querySelector(".integrity .restore-report.bad").textContent.trim(),
        locked: locked.map(x => [x.tagName === "SELECT" ? "シナリオ選択" : x.textContent.trim(), x.disabled]),
        restore: restore.map(x => x.disabled),
      };
    });
    assert.ok(visible.banner.includes(status) && visible.banner.includes(reason), visible.banner);
    assert.equal(visible.role, "alert");
    assert.equal(visible.integrity, reason);
    assert.ok(visible.locked.length >= 12 && visible.locked.every(([, locked]) => locked));
    assert.ok(visible.restore.length >= 2 && visible.restore.every(Boolean));
    assert.deepEqual(errors, []);
    assert.deepEqual(outboundPosts, []);
    await page.screenshot({ path: screenshot });
    console.log(JSON.stringify({ ...visible, outbound_posts: outboundPosts.length, browser: await browser.version() }));
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
