/* Chromium against genuine NSAD-Control data. The prior direct oracle supplied the six Gate 2 rows. */
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const puppeteer = require(process.env.QA_PUPPETEER || "puppeteer");

const [base, matrixFile, output] = process.argv.slice(2);
const scenarios = ["normal", "load_switch", "unknown_tag_hold", "structural_deviation",
  "comm_loss", "checkpoint_restart", "full_tour"];

async function api(route, body) {
  const response = await fetch(base + route, body === undefined ? {} : {
    method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify(body),
  });
  assert.equal(response.status, 200, route);
  return response.json();
}

async function play(scenario) {
  await api("/api/session/start", {scenario});
  const meta = await api("/api/session/meta");
  await api("/api/session/play", {speed: 0});
  for (let attempt = 0; attempt < 900; attempt++) {
    if ((await api("/api/session")).session.finished) {
      return {meta, ...(await api("/api/session/records"))};
    }
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  throw new Error("Scenario timeout " + scenario);
}

async function focus(page, row, length) {
  await page.$eval(".scrub-canvas", (canvas, row, length) => {
    const box = canvas.getBoundingClientRect();
    canvas.dispatchEvent(new MouseEvent("click", {
      bubbles: true, clientX: Math.round(box.x + box.width * row / length), clientY: box.y + 2,
    }));
  }, row, length);
  await page.waitForFunction(r => document.querySelector(".phase2 th").textContent === ("同一入力 row " + r), {}, row);
}

async function click(page, label) {
  const found = await page.evaluate(label => {
    const button = [...document.querySelectorAll(".controls button")].find(node => node.textContent.trim() === label);
    if (!button) return false;
    button.click();
    return true;
  }, label);
  assert.ok(found, label);
}

async function read(page) {
  return page.evaluate(() => {
    const get = (s) => document.querySelector(s)?.textContent.trim() ?? null;
    const all = (s) => [...document.querySelectorAll(s)].map(node => node.textContent.trim());
    const value = key => {
      const cell = [...document.querySelectorAll(".gate2 .kv")].find(node => node.querySelector(".k").textContent === key);
      return cell?.querySelector(".v-text").textContent ?? null;
    };
    return {
      ratios: all(".gate2 .ratio-val"), judgment: value("現フレーム STAGE 2"),
      audit: value("監査 AUDIT (RT)"), work: value("処理呼出しの作業 STAGE2 / 監査"),
      diagnosis: get(".gate2 .diag-head button"), diag_headers: all(".diag-matrix th"),
      diag_cells: [...document.querySelectorAll(".diag-matrix tbody td[title]")].map(node => [node.textContent, node.title, node.cellIndex]),
      incidents: all(".incidents button"), notification_returns: all(".episodes tr.notify .link"),
      statuses: all(".status-ja"), header: get(".horizon-banner"), stale: get(".stale-banner"),
      history_panels: [...document.querySelectorAll(".grid.stale .panel")].filter(node =>
        getComputedStyle(node, "::after").content.includes("履歴")).length,
      wave: all(".telemetry .tl-label .val"),
      transition_tally: [...document.querySelectorAll(".phase2 .kv")].find(node =>
        node.querySelector(".k").textContent.startsWith("Phase 2 警報行"))?.querySelector(".v-text").textContent,
    };
  });
}

function formatting(value, digits) {
  if (Math.abs(value) >= 1e5 || (value !== 0 && Math.abs(value) < .001)) return value.toExponential(2);
  return value.toFixed(digits);
}

async function main() {
  await fs.mkdir(output, {recursive: true});
  const cases = JSON.parse(await fs.readFile(matrixFile, "utf8"));
  const browser = await puppeteer.launch({
    ...(process.env.QA_CHROMIUM ? {executablePath: process.env.QA_CHROMIUM} : {}),
    args: ["--disable-dev-shm-usage", ...(process.env.QA_NO_SANDBOX === "1" ? ["--no-sandbox"] : [])],
  });
  try {
    const page = await browser.newPage();
    await page.browserContext().overridePermissions(base, ["clipboard-read", "clipboard-sanitized-write"]);
    await page.setViewport({width: 1920, height: 1080});
    const errors = [];
    page.on("pageerror", error => errors.push(String(error)));
    await page.evaluateOnNewDocument(() => {
      const Native = window.WebSocket;
      window.auditSocket = null;
      window.qaMessages = [];
      window.WebSocket = class extends Native {
        constructor(...args) {
          super(...args);
          window.auditSocket = this;
          this.addEventListener("message", event => {
            const message = JSON.parse(event.data);
            window.qaMessages.push(message);
          });
        }
      };
    });
    await page.goto(base + "/");
    const evidence = {browser: await browser.version(), route: cases.route, stage2: [], scenarios: {}, errors};
    let mode = "phase2";
    for (const scenario of scenarios) {
      const playthrough = await play(scenario);
      const {records, session_id, meta} = playthrough;
      assert.equal(meta.integrity.core.execution_path, cases.route);
      assert.equal(meta.integrity.phase2.execution_path, cases.route);
      await page.waitForFunction((session, head) => {
        const index = window.qaMessages.findLastIndex(m => m.type === "session" && m.session?.session_id === session);
        if (index < 0) return false;
        const done = window.qaMessages.slice(index).filter(m => m.type === "records")
          .reduce((n, m) => n + m.records.length, 0);
        return done === head && document.querySelector(".notice-line").textContent.includes("受信行 " + head);
      }, {}, session_id, records.length);
      const received = await page.evaluate(session => {
        const index = window.qaMessages.findLastIndex(m => m.type === "session" && m.session?.session_id === session);
        const rows = [];
        for (const msg of window.qaMessages.slice(index)) {
          if (msg.type !== "records") continue;
          if (msg.start !== rows.length) throw new Error("WebSocket cursor discontinuity");
          rows.push(...msg.records);
        }
        return rows;
      }, session_id);
      assert.deepEqual(received, records);
      const result = evidence.scenarios[scenario] = {rows: records.length, websocket_matches_rest: true};
      await click(page, "LIVE");
      if (scenario === "normal") {
        await focus(page, 18, records.length);
        const zero = await read(page);
        assert.equal(zero.ratios[1], "0.000");
        assert.match(zero.judgment, /未評価か厳密ゼロかは公開出力で判別不可/);
        result.zero = zero;
      }
      if (scenario === "load_switch") {
        await focus(page, 3, records.length);
        const fw = await read(page);
        assert.match(fw.header, /row 3.*までに返却/);
        assert.equal(records.slice(0, 4).filter(r => r.phase2?.status === "OBSERVED_ALARM").length, 0);
        result.early_inspect_transition_tally = fw.transition_tally;
        result.actual_alarm_frames_through_row_3 = 0;
      }
      if (scenario === "unknown_tag_hold") {
        const history = await read(page);
        assert.ok(records.at(-1).events.some(e => e.emits_notification));
        assert.ok(history.notification_returns.includes("row " + records.at(-1).row));
        result.terminal_notification = records.at(-1).row;
      }
      if (scenario === "structural_deviation") {
        await focus(page, 421, records.length);
        const early = await read(page);
        assert.ok(!early.diagnosis?.includes("返却 row 428"));
        await focus(page, 428, records.length);
        const late = await read(page);
        assert.match(late.diagnosis, /返却 row 428/);
        assert.equal(late.diag_headers.filter(x => x.includes("|z|最大成分 · 符号付き")).length, 2);
        const verdict = records[428].events.find(event =>
          event.engine === "phase2" && event.record?.spatial_verdict)?.record.spatial_verdict;
        assert.ok(verdict);
        assert.ok(late.diag_cells.some(([value]) => value.startsWith("-")));
        for (const [shown, tooltip, col] of late.diag_cells) {
          const [key, label] = tooltip.split(": z = ");
          const values = col === 1 ? verdict.path_a_z : verdict.path_b_z;
          assert.equal(label, String(values[key]));
          assert.equal(shown, formatting(values[key], 2));
          const axis = key.split("_")[0];
          assert.equal(Math.abs(values[key]), Math.max(...Object.entries(values)
            .filter(([component, value]) => component.startsWith(axis) && value !== null)
            .map(([, value]) => Math.abs(value))));
        }
        result.diagnosis = {row421: early.diagnosis, row428: late.diagnosis, axis_cells: late.diag_cells};
      }
      if (scenario === "comm_loss") {
        await focus(page, 315, records.length);
        const before = await read(page);
        assert.equal(before.incidents.length, 3);
        assert.ok(before.incidents.every(text => /row 315 時点で未復旧/.test(text)));
        await focus(page, 345, records.length);
        const after = await read(page);
        assert.equal(after.incidents.length, 3);
        assert.ok(after.incidents.every(text => /復旧確認 @row 345/.test(text)));
        assert.equal(after.incidents.filter(text => text.includes("推定 · NSAD")).length, 2);
        assert.equal(after.incidents.filter(text => text.includes("frame ID 差分")).length, 1);
        result.incident = {row315: before.incidents, row345: after.incidents};
        await page.setViewport({width: 1280, height: 1080});
        const expected = meta.stream_id;
        const copy = await page.$(".telemetry .copy");
        const title = await copy.evaluate(node => node.title);
        assert.ok(title.endsWith(expected));
        await copy.click();
        await page.waitForFunction(async expected => await navigator.clipboard.readText() === expected, {}, expected);
        const copied = await page.evaluate(() => navigator.clipboard.readText());
        assert.equal(copied, expected);
        result.full_identifier_at_1280 = {tooltip: title, copied};
        await page.setViewport({width: 1920, height: 1080});
      }
      for (const sample of cases.stage2.filter(x => x.scenario === scenario)) {
        if (mode !== sample.engine) {
          mode = sample.engine;
          const label = mode === "core" ? "CORE" : "PHASE 2";
          await click(page, label);
          await page.waitForFunction(label => document.querySelector(".gate2 .panel-sub")?.textContent.endsWith(label), {}, label);
        }
        await focus(page, sample.row, records.length);
        const dom = await read(page);
        assert.equal(dom.ratios[1], formatting(sample.stage2_ratio, 3));
        assert.equal(dom.judgment, "判定あり · " + sample.stage2_flagged);
        assert.equal(dom.audit, "判定 " + sample.audit_flagged);
        assert.equal(dom.work, "0 / 0 フレーム");
        evidence.stage2.push({scenario, row: sample.row, engine: sample.engine, ...dom});
        if (sample.row === 432) {
          await (await page.$(".gate2")).screenshot({path: path.join(output, "stage2-row432.jpg"), type: "jpeg", quality: 75});
        }
      }
      if (scenario === "full_tour") {
        await click(page, "LIVE");
        await page.evaluate(() => window.auditSocket.close());
        await page.waitForSelector(".stale-banner");
        const dom = await read(page);
        assert.match(dom.stale, /最終受信 row 1800.*現在の設備状態ではありません/);
        assert.ok(dom.history_panels >= 7 && dom.wave.some(value => /\d/.test(value)));
        result.disconnected = dom;
        await page.waitForFunction(() => window.auditSocket?.readyState === WebSocket.OPEN &&
          !document.querySelector(".stale-banner"));
      }
      if (mode !== "phase2") { await click(page, "PHASE 2"); mode = "phase2"; }
      await fs.writeFile(path.join(output, "browser.json"), JSON.stringify(evidence, null, 2) + "\n");
      console.log(scenario, records.length);
    }
    assert.equal(evidence.stage2.length, 6);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
