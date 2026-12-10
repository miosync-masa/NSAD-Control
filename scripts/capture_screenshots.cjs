// Capture the control-room screenshots in docs/screenshots from a running backend.
//
//   node scripts/capture_screenshots.cjs [base-url] [output-dir]
//
// Requires Playwright with Chromium (`require("playwright")`).  The backend must be
// running with NSAD_CONTROL_ALLOW_RESTART enabled (the default) and frontend/dist built.
// Every state shown is produced by the real NSAD engines through the public API calls
// below; nothing on the page is staged.
const { chromium } = require("playwright");
const path = require("path");

const base = process.argv[2] || "http://127.0.0.1:8765";
const out = path.resolve(process.argv[3] || path.join(__dirname, "..", "docs", "screenshots"));
const scale = Number(process.env.SCREENSHOT_SCALE || 2);

async function call(route, body) {
  const response = await fetch(base + route, {
    method: body === undefined ? "GET" : "POST",
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${route}: ${response.status} ${await response.text()}`);
  return response.json();
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function runToEnd(scenario) {
  await call("/api/session/start", { scenario });
  await call("/api/session/play", { speed: 0 });
  for (;;) {
    const status = await call("/api/session");
    if (status.session.finished) return status;
    await sleep(250);
  }
}

async function waitRows(page, rows) {
  await page.waitForFunction((n) => document.body.innerText.includes(`受信行 ${n}`), rows, { timeout: 120000 });
}

async function inspect(page, row, total) {
  const box = await page.locator(".scrub-canvas").boundingBox();
  await page.mouse.click(box.x + (box.width * row) / total, box.y + box.height / 2);
  await sleep(900);
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: scale });
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  // Refused WebSocket reconnects while the backend restarts are expected, not page faults.
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("ERR_CONNECTION_REFUSED")) errors.push(message.text());
  });
  const shot = async (name) => {
    await page.screenshot({ path: path.join(out, name) });
    console.log("saved", name);
  };

  // 1-4: the full tour, run to its end, then inspected at characteristic rows.
  const tour = await runToEnd("full_tour");
  const total = tour.session.rows + 1;
  await page.goto(base + "/");
  await waitRows(page, tour.session.head);
  await inspect(page, 1150, total);
  await shot("01_overview_structural_deviation.png");
  await inspect(page, 640, total);
  await shot("02_unknown_tag_hold.png");
  await inspect(page, 950, total);
  await shot("03_comm_loss_scripted.png");
  await inspect(page, 1300, total);
  await page.locator(".episodes tbody tr.notify").first().click();
  await sleep(600);
  await shot("04_episode_detail.png");
  await page.keyboard.press("Escape");
  await page.locator(".modal").click({ position: { x: 5, y: 5 } });

  // 5-6: checkpoint, backend restart, restore.
  const run = await runToEnd("checkpoint_restart");
  const before = (await call("/api/health")).boot_id;
  await call("/api/system/restart", {});
  for (;;) {
    await sleep(500);
    try {
      if ((await call("/api/health")).boot_id !== before) break;
    } catch {
      /* restarting */
    }
  }
  await page.reload();
  await sleep(2500);
  await shot("05_after_backend_restart.png");
  const checkpoint = (await call("/api/checkpoints")).checkpoints.find(
    (c) => c.kind === "scripted" && c.session_id === run.session.session_id,
  );
  await call(`/api/checkpoints/${checkpoint.checkpoint_id}/restore`, {});
  await call("/api/session/play", { speed: 0 });
  await sleep(4000);
  await shot("06_restored_and_continued.png");

  // 7: live single-engine view during play, 8: narrow layout.
  await call("/api/session/start", { scenario: "load_switch" });
  await call("/api/session/play", { speed: 32 });
  await sleep(9000);
  await page.locator(".controls button", { hasText: /^CORE$/ }).click();
  await sleep(1200);
  await shot("07_live_core_view_load_switch.png");
  await call("/api/session/pause", {});
  await page.setViewportSize({ width: 1280, height: 900 });
  await sleep(1200);
  await page.screenshot({ path: path.join(out, "08_responsive_1280.png"), fullPage: true });
  console.log("saved 08_responsive_1280.png");
  console.log("page errors:", JSON.stringify(errors));
  await browser.close();
  if (errors.length) process.exitCode = 1;
})();
