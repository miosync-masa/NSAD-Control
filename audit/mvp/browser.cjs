/* Real Chromium, independently comparing DOM and received WebSocket records with REST. */
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const puppeteer = require(process.env.QA_PUPPETEER || "puppeteer");

const [base = "http://127.0.0.1:8767", destination = "/tmp/nsad-control-browser"] = process.argv.slice(2);
const scenarios = [
  ["normal", 125], ["load_switch", 260], ["unknown_tag_hold", 345],
  ["structural_deviation", 440], ["comm_loss", 315], ["checkpoint_restart", 365], ["full_tour", 1150],
];
const statusNames = {
  OBSERVED_NORMAL: "観測正常", OBSERVED_ALARM: "逸脱検知", OBSERVED_UNKNOWN_REGIME: "未知状態",
  CONTEXT_UNSEEN_OR_THIN_HOLD: "判定保留", UNOBSERVABLE_MISSING_VALUE: "観測不能", COMM_LOSS_GAP: "通信途絶",
};
const scorers = ["jump", "gradual", "drift", "reconstruction", "kernel", "structural"];
const axes = ["location", "variance", "coupling", "temporal"];
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function http(route, body) {
  const response = await fetch(base + route, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  assert.equal(response.status, 200, route + " " + response.status);
  return response.json();
}

async function until(predicate, label) {
  for (let i = 0; i < 1000; i++) {
    if (await predicate()) return;
    await sleep(100);
  }
  throw new Error("Wait expired: " + label);
}

function formatted(value, decimals, missing) {
  if (value == null) return missing;
  if (Math.abs(value) >= 1e5 || (Math.abs(value) > 0 && Math.abs(value) < .001)) return value.toExponential(2);
  return value.toFixed(decimals);
}

async function button(page, label) {
  await page.waitForFunction(label => [...document.querySelectorAll("button")].some(
    candidate => candidate.textContent.trim() === label && !candidate.disabled), {}, label);
  const clicked = await page.evaluate(label => {
    const target = [...document.querySelectorAll("button")].find(candidate =>
      candidate.textContent.trim() === label && !candidate.disabled);
    if (!target) return false;
    target.click();
    return true;
  }, label);
  assert.ok(clicked, "Button " + label);
}

async function inspect(page, row, total) {
  await page.$eval(".scrub-canvas", (canvas, row, total) => {
    canvas.scrollIntoView({block: "nearest"});
    const bounds = canvas.getBoundingClientRect();
    // Browser MouseEvent rounds client coordinates to integer CSS pixels.
    const x = Math.round(bounds.left + bounds.width * row / total);
    canvas.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: x, clientY: bounds.top + 2 }));
  }, row, total);
  await page.waitForFunction(r => {
    const matched = document.querySelector(".phase2 th")?.textContent.match(/row (\d+)/);
    return matched && Math.abs(+matched[1] - r) <= 1;
  }, {}, row);
  return page.$eval(".phase2 th", element => Number(element.textContent.match(/row (\d+)/)[1]));
}

async function dom(page) {
  return page.evaluate(() => {
    const texts = selector => [...document.querySelectorAll(selector)].map(e => e.textContent.trim());
    const kv = selector => Object.fromEntries([...document.querySelectorAll(selector + " .kv")].map(
      e => [e.querySelector(".k").textContent, e.querySelector(".v").textContent]));
    return {
      panels: [...new Set(texts(".panel-code"))].sort(), status: texts(".status-ja"),
      sy: texts(".badge.origin")[0], telemetry: kv(".telemetry"), waveform: texts(".tl-label .val"),
      combined: texts(".gate1 .hex-big"), nodes: texts(".gate1 .node-val"), tau: texts(".gate1 .node-tau"),
      gate2: texts(".gate2 .ratio-val"), gate2Info: kv(".gate2"), focus: texts(".phase2 th")[0],
      tags: texts(".phase2 .tag-name"), hold: texts(".phase2 .hold-ja"), ledger: kv(".ledger"),
      source: texts(".gate2 .diag-head button")[0] ?? null,
      axis: [...document.querySelectorAll(".diag-matrix tbody tr")].map(row => [...row.cells].map(
        cell => ({ text: cell.textContent.trim(), label: cell.title }))),
      notificationRows: texts(".episodes tbody .notify").length,
      notices: texts(".episodes tbody a, .episodes tbody tr .link"),
      incidents: texts(".incidents button"), integrity: kv(".integrity"),
      canvasCount: document.querySelectorAll("main canvas").length,
      clipped: document.documentElement.scrollWidth > innerWidth,
      scrollHeight: document.documentElement.scrollHeight,
      receive: texts(".notice-line .muted")[0],
    };
  });
}

function compareRow(read, row, meta) {
  assert.deepEqual(read.panels, [..."ABCDEFG"]);
  assert.match(read.sy, /SYNTHETIC/);
  assert.equal(read.integrity["NSAD 由来"], "VERIFIED");
  for (const [name, title] of [["core", "CORE"], ["phase2", "PHASE 2"]]) {
    assert.ok(read.integrity["実行経路 " + title].startsWith(meta.integrity[name].execution_path + " "));
  }
  if (row.kind === "lost") {
    assert.deepEqual(read.status, ["通信途絶", "通信途絶"]);
    assert.equal(read.telemetry["元 FRAME ID"], "未受信");
    assert.deepEqual(read.gate2, ["未受信", "未受信", "未受信"]);
    assert.ok(read.waveform.every(value => value === "NO SIG"));
    return;
  }
  assert.equal(read.telemetry["元 FRAME ID"], String(row.frame_id));
  assert.equal(read.telemetry["採取時刻 (UTC)"], new Date(row.timestamp * 1000).toISOString().replace("T", " ").replace(".000Z", "Z"));
  assert.deepEqual(read.waveform, row.engine_input.map(value => formatted(value, 2, "—")));
  assert.deepEqual(read.status, ["core", "phase2"].map(name => statusNames[row[name].status]));
  assert.deepEqual(read.tags, [row.tag]);
  assert.equal(read.hold[0], row.phase2.hold ? "HOLD 保留中" : "HOLD なし");
  for (const [i, name, title] of [[0, "core", "CORE"], [1, "phase2", "PHASE 2"]]) {
    const view = row[name];
    const reason = view.hold ? "HOLD 保留" : !view.observable ? "観測不能" : "—";
    const g1 = view.gate1;
    assert.equal(read.combined[i], formatted(g1.score, 3, reason));
    assert.deepEqual(read.nodes.slice(6 * i, 6 * i + 6), scorers.map(key => formatted(g1.scorers[key], 3, reason)));
    const fitted = meta.boundaries[name].scorer_thresholds[String(g1.regime)];
    assert.deepEqual(read.tau.slice(6 * i, 6 * i + 6), scorers.map(key => "τ " + formatted(fitted?.[key], 3, "—")));
    assert.equal(read.ledger[title + " 台帳"], formatted(view.ledger, 3, "—"));
    if (i === 1) {
      const g2 = view.gate2;
      assert.deepEqual(read.gate2, [
        formatted(g2.stage1_ratio, 3, reason),
        g2.stage2_evaluations ? formatted(g2.stage2_ratio, 3, reason) : view.observable ? "未実行" : reason,
        formatted(g2.realtime_ratio, 3, reason),
      ]);
    }
  }
}

function checkAxes(read, verdict) {
  for (const [i, axis] of axes.entries()) {
    for (const [j, key] of [[1, "path_a_z"], [2, "path_b_z"]]) {
      const values = Object.entries(verdict[key] || {}).filter(([name, value]) => name.startsWith(axis) && value !== null);
      values.sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
      if (values.length) {
        assert.equal(read.axis[i][j].text, formatted(values[0][1], 2, "—"));
        assert.equal(read.axis[i][j].label, values[0][0]);
      }
    }
  }
}

async function waitFront(page, head) {
  await page.waitForFunction(n => Number(document.querySelector(".notice-line .muted")?.textContent.match(/受信行 (\d+)/)?.[1]) === n,
                             { timeout: 30000 }, head);
}

async function trackedRows(page, session) {
  return page.evaluate(id => {
    let current = null;
    let records = [];
    for (const msg of window.auditMessages) {
      if (msg.type === "session") {
        current = msg.session?.session_id;
        records = [];
      } else if (msg.type === "reset" && current === id) {
        records.splice(msg.keep_until);
      } else if (msg.type === "records" && current === id) {
        if (msg.start !== records.length) throw new Error("Noncontiguous browser stream");
        records.push(...msg.records);
      }
    }
    return records;
  }, session);
}

async function main() {
  await fs.mkdir(destination, { recursive: true });
  const browser = await puppeteer.launch({
    ...(process.env.QA_CHROMIUM ? {executablePath: process.env.QA_CHROMIUM} : {}),
    args: ["--disable-dev-shm-usage", ...(process.env.QA_NO_SANDBOX === "1" ? ["--no-sandbox"] : [])],
  });
  try {
    const page = await browser.newPage();
    await page.setViewport({width: 1920, height: 1080});
    const errors = [];
    page.on("pageerror", e => errors.push(String(e)));
    page.on("dialog", dialog => void dialog.accept());
    await page.evaluateOnNewDocument(() => {
      const Original = window.WebSocket;
      window.auditMessages = [];
      window.auditSockets = [];
      window.WebSocket = class extends Original {
        constructor(...args) {
          super(...args);
          window.auditSockets.push(this);
          this.addEventListener("message", event => window.auditMessages.push(JSON.parse(event.data)));
        }
      };
    });
    await page.goto(base + "/");
    await page.waitForFunction(() => document.querySelectorAll("select option").length === 7);
    await waitFront(page, 0);
    const evidence = { browser: await browser.version(), scenarios: {}, findings: {}, empty: {
      ready: await page.$eval(".empty-banner", e => /セッションなし/.test(e.textContent)),
      panels: (await dom(page)).panels,
    }};
    const shots = name => page.screenshot({path: path.join(destination, name), quality: 70, type: "jpeg"});
    const cdp = await page.createCDPSession();

    for (const [id, wanted] of scenarios) {
      const width = id === "comm_loss" ? 1280 : 1920;
      await page.setViewport({width, height: 1080});
      if (id === "full_tour") await cdp.send("Emulation.setCPUThrottlingRate", {rate: 4});
      await page.select(".controls select", id);
      await button(page, "開始 START");
      await until(async () => (await http("/api/session")).session?.scenario === id, "scenario " + id);
      await button(page, "MAX");
      await button(page, "▶ 再生");
      let status;
      await until(async () => ((status = await http("/api/session")).session.finished), "finite end " + id);
      await waitFront(page, status.session.head);
      const data = (await http("/api/session/records")).records;
      const meta = await http("/api/session/meta");
      const routes = Object.fromEntries(Object.entries(meta.integrity).map(([name, info]) => [name, info.execution_path]));
      if (process.env.QA_ROUTE) assert.deepEqual(routes, {core: process.env.QA_ROUTE, phase2: process.env.QA_ROUTE});
      const received = await trackedRows(page, status.session.session_id);
      assert.deepEqual(received, data, "All browser WebSocket rows match REST: " + id);
      const played = await dom(page);
      const row = await inspect(page, wanted, data.length);
      const read = await dom(page);
      compareRow(read, data[row], meta);
      const samples = {width, engine_routes: routes, rows: data.length, inspected: row, status: read.status,
                       panels: read.panels, canvas_count: read.canvasCount, horizontal_overflow: read.clipped,
                       scroll_height: read.scrollHeight, longest_scenario_label: meta.scenario.title_en.length};
      evidence.scenarios[id] = samples;
      await page.setViewport({width: width === 1280 ? 1920 : 1280, height: 1080});
      const alternate = await dom(page);
      compareRow(alternate, data[row], meta);
      assert.equal(alternate.clipped, false, "Horizontal page overflow: " + id);
      samples.alternate_width = width === 1280 ? 1920 : 1280;
      samples.alternate_width_scroll_height = alternate.scrollHeight;
      await page.setViewport({width, height: 1080});
      if (id === "unknown_tag_hold") {
        assert.equal(read.hold[0], "HOLD 保留中");
        await shots("hold-1920.jpg");
      }
      if (id === "load_switch") {
        const reported = status.session.tallies.phase2.notifications;
        assert.ok(reported > 0);
        assert.ok(played.notificationRows > 0);
        samples.phase2_notification_candidates = reported;
        const fired = data.find(r => r.phase2?.status === "OBSERVED_ALARM");
        assert.ok(fired);
        const selected = await inspect(page, fired.row, data.length);
        const alarmView = await dom(page);
        compareRow(alarmView, data[selected], meta);
        assert.equal(alarmView.status[1], "逸脱検知");
        samples.alarm_row = selected;
      }
      if (id === "structural_deviation") {
        const diagnosed = data.flatMap((r) => r.events.map(event => ({r, event}))).find(
          ({event}) => event.type === "episode" && event.engine === "phase2" &&
          event.channel === "realtime" && event.record.primary_mechanism === "coupling_change" && event.record.spatial_verdict);
        assert.ok(diagnosed, "coupling diagnosis fixture");
        const alarm = data.find(r => r.row >= 420 && r.row < 780 &&
          ["OBSERVED_ALARM", "OBSERVED_UNKNOWN_REGIME"].includes(r.phase2?.status));
        assert.ok(alarm);
        const inspectedAlarm = await inspect(page, alarm.row, data.length);
        const alarmRead = await dom(page);
        compareRow(alarmRead, data[inspectedAlarm], meta);
        samples.structuralAlarm = { row: inspectedAlarm, status: alarmRead.status };
        const {r, event} = diagnosed;
        const focus = await inspect(page, event.start.row + 1, data.length);
        const early = await dom(page);
        samples.diagnosis = {start: event.start.row, returned: r.row, focus_before_return: focus, displayed_source: early.source};
        evidence.findings.diagnosisBeforeReturn = Boolean(focus < r.row && early.source?.includes("返却 row " + r.row));
        await shots("diagnosis-before-return.jpg");
        await inspect(page, r.row, data.length);
        const detail = await dom(page);
        assert.ok(detail.source?.includes("返却 row " + r.row));
        checkAxes(detail, event.record.spatial_verdict);
        samples.signedAxisPeaksUnderAbsHeader = detail.axis.flatMap(cells => cells.slice(1, 3)).filter(cell => cell.text.startsWith("-"));
        await page.click(".gate2 .diag-head button");
        await page.waitForSelector(".modal");
        samples.detailModal = await page.$eval(".modal", element => element.innerText.length > 100);
        await page.keyboard.press("Escape");
        if (await page.$(".modal")) await page.click(".modal button");
      }
      if (id === "comm_loss") {
        assert.ok(read.incidents.length >= 3);
        evidence.findings.incidentUsesFutureRecovery = read.incidents.some(s => s.includes("復旧確認"));
        samples.displayedIncidents = read.incidents;
        await shots("outage-1280.jpg");
      }
      if (id === "checkpoint_restart") {
        const saved = status.checkpoints.find(c => c.kind === "scripted" && c.session_id === status.session.session_id);
        assert.ok(saved);
        const boot = status.server.boot_id;
        await button(page, "バックエンド再起動");
        await until(async () => {
          try { return (await http("/api/health")).boot_id !== boot; } catch { return false; }
        }, "changed boot ID");
        await waitFront(page, 0);
        await page.waitForSelector(".empty-banner");
        await page.waitForFunction(id => [...document.querySelectorAll(".ckpt span")].some(s => s.title === id), {}, saved.checkpoint_id);
        await page.evaluate(id => [...document.querySelectorAll(".ckpt")].find(
          box => box.querySelector("span").title === id).querySelector("button").click(), saved.checkpoint_id);
        await waitFront(page, saved.position.next_row);
        await page.waitForSelector(".restore-report.ok");
        await button(page, "MAX");
        await button(page, "▶ 再生");
        await until(async () => (await http("/api/session")).session.finished, "restored run completed");
        await waitFront(page, data.length);
        const resumed = (await http("/api/session/records")).records;
        const stable = source => source.map(({returned_wall_utc, latency_ms, ...record}) => record);
        assert.deepEqual(stable(resumed), stable(data));
        assert.deepEqual(await trackedRows(page, saved.session_id), resumed);
        samples.restart_restored_at = saved.position.next_row;
        await shots("resumed-1920.jpg");
      }
      if (id === "full_tour") {
        // Exercise the app's real reconnect handler while retaining the populated page.
        const old = await page.evaluate(() => {
          const open = window.auditSockets.at(-1);
          open.close();
          return window.auditSockets.length;
        });
        await page.waitForFunction(() => [...document.querySelectorAll(".status-ja")].some(
          cell => cell.textContent === "接続断"));
        const linkLost = await dom(page);
        evidence.findings.staleValuesDuringDisconnect = {
          status: linkLost.status, combined: linkLost.combined, waveform: linkLost.waveform,
          shown: linkLost.waveform.some(value => /^[-+]?\d/.test(value)),
        };
        await shots("disconnected-1920.jpg");
        await page.waitForFunction(n => window.auditSockets.length > n &&
          window.auditSockets.at(-1).readyState === WebSocket.OPEN, {}, old);
        await waitFront(page, data.length);
        assert.deepEqual(await trackedRows(page, status.session.session_id), data);
        samples.reconnect = true;
        const target = await inspect(page, 503, data.length);
        await page.evaluate(() => [...document.querySelectorAll(".controls button")].find(
          b => b.textContent.includes("へシーク")).click());
        let rewind;
        let intermediateHead = null;
        await until(async () => {
          rewind = (await http("/api/session")).session;
          if (rewind.head < data.length && rewind.head !== target) intermediateHead ??= rewind.head;
          return rewind.head === target;
        }, "backward seek");
        await waitFront(page, rewind.head);
        const prefix = (await http("/api/session/records")).records;
        assert.deepEqual(await trackedRows(page, rewind.session_id), prefix);
        samples.rewind = rewind.head;
        samples.intermediate_seek_head = intermediateHead;
        samples.cpu_throttling = 4;
      }
      if (id === "normal") {
        const zeroRow = data.find(r => r.phase2?.observable && r.phase2.gate2.stage1_ratio === 0);
        if (zeroRow) {
          await inspect(page, zeroRow.row, data.length);
          samples.observedZero = { row: zeroRow.row, value: (await dom(page)).gate2[0] };
          assert.equal(samples.observedZero.value, "0.000");
        }
      }
      const end = data.at(-1);
      samples.flush_notifications = end.events.filter(e => e.emits_notification).length;
      if (samples.flush_notifications) {
        samples.notificationRowsAtLive = played.notificationRows;
        samples.flush_return_row_visible_at_live = played.notices.includes("row " + end.row);
      }
      await button(page, "LIVE");
      console.log(id, data.length, JSON.stringify(samples));
      await fs.writeFile(path.join(destination, "browser.json"), JSON.stringify(evidence, null, 2) + "\n");
    }
    // An isolated second page supplies a longer heading through the normal WebSocket
    // message shape. Engine values and the live session remain unchanged.
    const longPage = await browser.newPage();
    longPage.on("pageerror", e => errors.push(String(e)));
    await longPage.setViewport({width: 1280, height: 1080});
    const longLabel = "長い運転条件ラベル".repeat(20);
    await longPage.evaluateOnNewDocument(label => {
      const Original = window.WebSocket;
      window.WebSocket = class extends Original {
        constructor(...args) {
          super(...args);
          this.addEventListener("message", event => {
            const message = JSON.parse(event.data);
            if (message.meta?.scenario) {
              message.meta.scenario.title = label;
              Object.defineProperty(event, "data", {value: JSON.stringify(message)});
            }
          });
        }
      };
    }, longLabel);
    await longPage.goto(base + "/");
    await longPage.waitForFunction(label => document.querySelector(".clockbox")?.textContent.includes(label), {}, longLabel);
    evidence.longLabel1280 = await longPage.$eval(".clockbox > div", (node, label) => ({
      characters: label.length, preservedInDOM: node.textContent.includes(label),
      shownWithoutTextClipping: node.scrollWidth <= node.clientWidth,
      horizontalPageOverflow: document.documentElement.scrollWidth > innerWidth,
    }), longLabel);
    await longPage.close();
    evidence.uncaughtBrowserErrors = errors;
    await fs.writeFile(path.join(destination, "browser.json"), JSON.stringify(evidence, null, 2) + "\n");
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
