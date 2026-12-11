/* Independent QA-G & QA-H real-Chromium operational replay and UI contract probe. */
const fs = require("node:fs/promises");
const path = require("node:path");
const assert = require("node:assert/strict");
const puppeteer = require(process.env.QA_PUPPETEER || "puppeteer-core");

async function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function apiJson(baseUrl, route, body) {
  const res = await fetch(
    `${baseUrl}/api/${route}`,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`HTTP ${res.status} on ${route}: ${txt}`);
  }
  return res.json();
}

async function main() {
  const [baseUrl, mainReplayId, cfReplayId, outDir, screenshotDir] = process.argv.slice(2);
  if (!baseUrl || !mainReplayId || !cfReplayId || !outDir || !screenshotDir) {
    throw new Error(
      "usage: node probe_p2_browser.cjs <URL> <MAIN_REPLAY_ID> <CF_REPLAY_ID> <OUT_JSON_DIR> <SCREENSHOT_DIR>",
    );
  }
  await fs.mkdir(outDir, { recursive: true });
  await fs.mkdir(screenshotDir, { recursive: true });

  const browser = await puppeteer.launch({
    executablePath: process.env.QA_CHROMIUM,
    headless: true,
    args: process.env.QA_NO_SANDBOX === "1" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
  });

  try {
    const browserVersion = await browser.version();
    await apiJson(baseUrl, "session/start", { scenario: mainReplayId });
    const meta = await apiJson(baseUrl, "session/meta");
    assert.equal(meta.scenario.origin, "real");
    assert.equal(meta.scenario.rows, 34333);

    const page = await browser.newPage();
    const consoleErrors = [];
    const restartWindowDisconnectLogs = [];
    let inExpectedRestartWindow = false;
    const pageErrors = [];
    const wsErrors = [];

    page.on("pageerror", (err) => pageErrors.push(String(err)));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        const text = msg.text();
        if (inExpectedRestartWindow && text.includes("ERR_CONNECTION_REFUSED")) {
          restartWindowDisconnectLogs.push(text);
        } else {
          consoleErrors.push(text);
        }
      }
    });
    page.on("dialog", async (dialog) => {
      await dialog.accept();
    });

    const cdp = await page.createCDPSession();
    await cdp.send("Network.enable");
    let wsRowsReceived = 0;
    let wsRecordBatches = 0;
    let wsUtf8Bytes = 0;
    cdp.on("Network.webSocketFrameReceived", ({ response }) => {
      const payload = response.payloadData || "";
      wsUtf8Bytes += Buffer.byteLength(payload, "utf8");
      try {
        const msg = JSON.parse(payload);
        if (msg.type === "records" && msg.start === wsRowsReceived) {
          for (let i = 0; i < msg.records.length; i += 1) {
            if (msg.records[i].row !== wsRowsReceived + i) {
              wsErrors.push(`row mismatch at batch ${msg.start} offset ${i}`);
              break;
            }
          }
          wsRowsReceived += msg.records.length;
          wsRecordBatches += 1;
        }
      } catch (e) {
        wsErrors.push(`invalid WS JSON: ${String(e)}`);
      }
    });

    await page.setViewport({ width: 1920, height: 1080 });
    await page.goto(baseUrl, { waitUntil: "networkidle2" });
    await page.waitForFunction(
      (streamId) => document.querySelector(".kv-grid") && document.body.innerText.includes(streamId),
      { timeout: 30000 },
      meta.stream_id,
    );

    // Check scenario selector contains synthetic + tagged real deployments, and NOT tagless core deployment
    const scenarioOptions = await page.$$eval(".controls select option", (opts) =>
      opts.map((o) => ({ value: o.value, text: o.textContent.trim() })),
    );
    const hasTaglessCoreInUi = scenarioOptions.some((o) => o.value.includes("-core-"));
    const hasMainReplayInUi = scenarioOptions.some((o) => o.value === mainReplayId);

    const metricsBefore = await page.metrics();
    const tPlay0 = Date.now();
    await apiJson(baseUrl, "session/play", { speed: 0 });

    const deadline = Date.now() + 480000;
    while (wsRowsReceived < meta.scenario.rows + 1 && Date.now() < deadline) {
      await sleep(100);
    }
    const replayWallMs = Date.now() - tPlay0;
    assert.equal(wsRowsReceived, 34334, `Expected 34334 WS rows, got ${wsRowsReceived}`);

    await page.waitForFunction(
      () =>
        document.querySelector(".clockbox > div:nth-child(2)")?.textContent.trim() === "ROW 34332 / 34333" &&
        document.querySelector(".notice-line")?.innerText.includes("受信行 34334"),
      { timeout: 30000 },
    );
    await sleep(250);
    const metricsAfterFullReplay = await page.metrics();

    // 1. Verify recorded-data badges, raw timestamp in seconds (not 1970 UTC), 5 features, and 6 Gate 1 observers
    const domAudit = await page.evaluate(() => {
      const badges = Array.from(document.querySelectorAll(".mode-badges .badge")).map((el) =>
        el.textContent.trim(),
      );
      const clockText = document.querySelector(".clockbox")?.innerText ?? "";
      const tlRows = Array.from(document.querySelectorAll(".telemetry-labels .tl-label")).map((el) => {
        const spans = Array.from(el.querySelectorAll("span")).map((s) => s.textContent.trim());
        return { name: spans[0], engineUnit: spans[1], rawText: spans[2], engineVal: spans[3] };
      });
      const gate1Panels = Array.from(document.querySelectorAll(".panel.gate1")).map((panel) => ({
        subtitle: panel.querySelector(".panel-sub")?.textContent.trim(),
        nodesJa: Array.from(panel.querySelectorAll(".node-ja")).map((n) => n.textContent.trim()),
        nodesEn: Array.from(panel.querySelectorAll(".node-en")).map((n) => n.textContent.trim()),
      }));
      const compareHeader = Array.from(document.querySelectorAll("table.compare thead th")).map((th) =>
        th.textContent.trim(),
      );
      const telemetryKvs = Object.fromEntries(
        Array.from(document.querySelectorAll(".panel.telemetry .kv")).map((kv) => [
          kv.querySelector(".k")?.textContent.trim(),
          kv.querySelector(".v-text")?.textContent.trim(),
        ]),
      );
      const noticeFooter = document.querySelector(".notice-line")?.innerText.trim() ?? "";
      const episodesCount = document.querySelectorAll("table.episodes tbody tr").length;
      const incidentsCount = document.querySelectorAll(".incidents button.incident").length;
      const unseenSwitchCount = document.querySelectorAll(".switch-log button.switch.unseen").length;
      return {
        badges,
        clockText,
        tlRows,
        gate1Panels,
        compareHeader,
        telemetryKvs,
        noticeFooter,
        episodesCount,
        incidentsCount,
        unseenSwitchCount,
      };
    });

    assert.ok(domAudit.badges.includes("記録再生 REAL DATA REPLAY"));
    assert.ok(domAudit.badges.includes("DEMO · SHADOW MODE"));
    assert.ok(domAudit.badges.includes("制御出力なし · NO CONTROL OUTPUT"));
    assert.ok(!domAudit.clockText.includes("1970-"), "Source seconds must never be rendered as 1970 UTC");
    assert.ok(domAudit.clockText.includes("691190 s"));
    assert.deepEqual(
      domAudit.tlRows.map((r) => [r.name, r.engineUnit]),
      [
        ["cpu_util_percent", "%"],
        ["mem_util_percent", "%"],
        ["net_in", "normalized/10s"],
        ["net_out", "normalized/10s"],
        ["disk_io_percent", "%"],
      ],
    );
    assert.equal(domAudit.gate1Panels.length, 2);
    for (const gp of domAudit.gate1Panels) {
      assert.equal(gp.nodesEn.length, 6);
      assert.deepEqual(gp.nodesEn, ["JUMP", "GRADUAL", "DRIFT", "RECONSTRUCTION", "KERNEL", "STRUCTURAL"]);
    }
    assert.equal(domAudit.telemetryKvs["取得状態"], "記録再生");
    assert.ok("原記録 ID" in domAudit.telemetryKvs);
    assert.ok("seconds from trace origin" in domAudit.telemetryKvs);

    // Save full-page LIVE screenshots at 1920 and 1280 widths
    await page.setViewport({ width: 1920, height: 1080 });
    await sleep(200);
    const live1920Path = path.join(screenshotDir, "p2_recorded_live_1920.png");
    await page.screenshot({ path: live1920Path, fullPage: true });

    await page.setViewport({ width: 1280, height: 1080 });
    await sleep(200);
    const width1280Layout = await page.evaluate(() => ({
      innerWidth: window.innerWidth,
      docScrollWidth: document.documentElement.scrollWidth,
      panelsVisible: document.querySelectorAll(".panel").length,
    }));
    const live1280Path = path.join(screenshotDir, "p2_recorded_live_1280.png");
    await page.screenshot({ path: live1280Path, fullPage: true });
    await page.setViewport({ width: 1920, height: 1080 });
    await sleep(150);

    // 2. Open EpisodeDetail modal from Panel F to verify 3-clock separation (at full 34,334-row state)
    assert.ok(domAudit.episodesCount > 0, "Expected episodes in Panel F");
    await page.$eval("table.episodes tbody tr td:first-child", (el) => el.click());
    await page.waitForSelector(".modal .clocks", { timeout: 10000 });
    const episodeModalAudit = await page.evaluate(() => {
      const headers = Array.from(document.querySelectorAll(".modal table.clocks thead th")).map((th) =>
        th.textContent.trim(),
      );
      const rows = Array.from(document.querySelectorAll(".modal table.clocks tbody tr")).map((tr) =>
        Array.from(tr.querySelectorAll("td")).map((td) => td.textContent.trim()),
      );
      return { headers, rows };
    });
    assert.deepEqual(episodeModalAudit.headers, [
      "時計",
      "seconds from trace origin",
      "内部有効観測指数",
      "元 frame ID",
      "行",
    ]);
    await page.$eval(".modal header button", (el) => el.click());
    await page.waitForFunction(() => !document.querySelector(".modal"), { timeout: 10000 });

    // 3. Click an acquisition gap incident in Panel F to inspect a real trace gap, then return to LIVE
    assert.ok(domAudit.incidentsCount > 0, "Expected comm_loss incidents in Panel F");
    await page.$eval(".incidents button.incident", (el) => el.click());
    await page.waitForSelector(".horizon-banner", { timeout: 10000 });
    const gapInspectState = await page.evaluate(() => ({
      horizon: document.querySelector(".horizon-banner")?.innerText.trim(),
      acqState: Array.from(document.querySelectorAll(".panel.telemetry .kv"))
        .find((el) => el.querySelector(".k")?.textContent.trim() === "取得状態")
        ?.querySelector(".v-text")
        ?.textContent.trim(),
    }));
    assert.equal(gapInspectState.acqState, "記録再生");
    await page.evaluate(() => {
      const btn = Array.from(document.querySelectorAll(".controls button")).find(
        (b) => b.textContent.trim() === "LIVE",
      );
      btn.click();
    });
    await page.waitForFunction(() => !document.querySelector(".horizon-banner"), { timeout: 10000 });

    // 4. Fresh browser tab full WS resync check (all 34,334 rows, 0 duplicates)
    const resyncPage = await browser.newPage();
    await resyncPage.setViewport({ width: 1920, height: 1080 });
    await resyncPage.goto(baseUrl, { waitUntil: "networkidle2" });
    await resyncPage.waitForFunction(
      () => document.querySelector(".notice-line")?.innerText.includes("受信行 34334"),
      { timeout: 90000 },
    );
    const resyncFooter = await resyncPage.$eval(".notice-line", (el) => el.innerText.trim());
    assert.ok(resyncFooter.includes("重複受信破棄 0 · 受信行 34334"));
    await resyncPage.close();

    // 5. Seek to row 552 so row 549 (tier1_std_batch|steady_active, Phase 2 HOLD) is in Panel D's visible switch-log,
    //    then click `.switch-log button.switch.unseen` to enter INSPECT on exact row 549!
    await apiJson(baseUrl, "session/seek", { row: 552 });
    await page.waitForFunction(
      () => document.querySelector(".notice-line")?.innerText.includes("受信行 552"),
      { timeout: 60000 },
    );
    await page.waitForSelector(".switch-log button.switch.unseen", { timeout: 10000 });
    await page.$eval(".switch-log button.switch.unseen", (el) => el.click());
    await page.waitForSelector(".horizon-banner", { timeout: 10000 });
    const holdInspectAudit = await page.evaluate(() => {
      const horizonText = document.querySelector(".horizon-banner")?.innerText.trim() ?? "";
      const holdBoxText = document.querySelector(".panel.phase2 .hold-box")?.innerText.trim() ?? "";
      const tagNowText = document.querySelector(".panel.phase2 .tag-now")?.innerText.trim() ?? "";
      const compareRows = Object.fromEntries(
        Array.from(document.querySelectorAll("table.compare tbody tr")).map((tr) => {
          const tds = Array.from(tr.querySelectorAll("td")).map((td) => td.textContent.trim());
          return [tds[0], { core: tds[1], phase2: tds[2], differs: tr.classList.contains("differs") }];
        }),
      );
      return { horizonText, holdBoxText, tagNowText, compareRows };
    });
    assert.ok(holdInspectAudit.holdBoxText.includes("HOLD 保留中"));
    assert.ok(holdInspectAudit.tagNowText.includes("代用判定なし"));
    assert.equal(holdInspectAudit.compareRows["運用状態"].phase2, "判定保留");
    assert.equal(holdInspectAudit.compareRows["有効観測指数"].phase2, "未加算");
    const holdShotPath = path.join(screenshotDir, "p2_inspect_hold_1920.png");
    await page.screenshot({ path: holdShotPath, fullPage: true });

    // 6. UI Seek (from INSPECT row 549 -> truncates 552 -> 549), UI Save, Simulated Outage, Backend Restart (WS reconnect), Cross-Boot UI Restore
    const bootBeforeRestart = (await apiJson(baseUrl, "health")).boot_id;
    const seekBtnExists = await page.evaluate(() => {
      const btn = Array.from(document.querySelectorAll(".controls button.warn")).find((b) =>
        b.textContent.includes("へシーク"),
      );
      if (!btn) return false;
      btn.click();
      return true;
    });
    assert.ok(seekBtnExists, "Expected seek button while in INSPECT");
    await page.waitForFunction(
      () =>
        !document.querySelector(".horizon-banner") &&
        !document.querySelector(".notice-line")?.innerText.includes("受信行 552"),
      { timeout: 60000 },
    );
    const afterSeekRows = await page.evaluate(() => {
      const m = document.querySelector(".notice-line")?.innerText.match(/受信行 (\d+)/);
      return m ? Number(m[1]) : -1;
    });
    assert.ok(afterSeekRows > 0 && afterSeekRows < 552);

    // Save checkpoint via UI button (`チェックポイント保存`)
    await page.evaluate(() => {
      const btn = Array.from(document.querySelectorAll(".controls button")).find((b) =>
        b.textContent.includes("チェックポイント保存"),
      );
      btn.click();
    });
    await page.waitForSelector(".checkpoints .ckpt button", { timeout: 60000 });

    // Toggle simulated outage (`通信途絶 模擬`) to verify real vs simulated provenance label!
    await apiJson(baseUrl, "session/comm-loss", { active: true });
    await apiJson(baseUrl, "session/play", { speed: 1 });
    await page.waitForFunction(
      () => document.body.innerText.includes("模擬途絶 · SIMULATED OUTAGE"),
      { timeout: 30000 },
    );
    await apiJson(baseUrl, "session/pause", {});
    const simulatedOutageProvenanceVerified = true;

    assert.deepEqual(consoleErrors, [], "Expected 0 console errors prior to intentional backend restart");
    // Trigger real backend restart via UI button (`バックエンド再起動`) -> verifies WS disconnect & automatic reconnect to new boot_id!
    inExpectedRestartWindow = true;
    await page.evaluate(() => {
      const btn = Array.from(document.querySelectorAll(".controls button.danger")).find((b) =>
        b.textContent.includes("バックエンド再起動"),
      );
      btn.click();
    });
    let bootAfterRestart = bootBeforeRestart;
    const restartDeadline = Date.now() + 30000;
    while (Date.now() < restartDeadline) {
      try {
        const h = await apiJson(baseUrl, "health");
        if (h.boot_id && h.boot_id !== bootBeforeRestart) {
          bootAfterRestart = h.boot_id;
          break;
        }
      } catch (_e) {
        // backend execv window
      }
      await sleep(120);
    }
    assert.notEqual(bootAfterRestart, bootBeforeRestart, "Expected distinct boot_id after backend restart");
    await page.waitForFunction(
      (shortBoot) =>
        document.querySelector(".link-open") &&
        document.body.innerText.includes(`boot ${shortBoot}`) &&
        document.querySelector(".empty-banner"),
      { timeout: 30000 },
      bootAfterRestart.slice(0, 8),
    );
    inExpectedRestartWindow = false;

    // Restore the saved checkpoint across backend restarts via UI `復元` button!
    await page.waitForSelector(".checkpoints .ckpt button", { timeout: 15000 });
    await page.$eval(".checkpoints .ckpt button", (el) => el.click());
    await page.waitForSelector(".restore-report.ok", { timeout: 180000 });
    const restoreBanner = await page.$eval(".restore-report.ok", (el) => el.innerText.trim());
    assert.ok(restoreBanner.includes("指紋一致 core true / phase2 true"));
    assert.ok(restoreBanner.includes("台帳ビット一致 true"));
    assert.ok(restoreBanner.includes("wheel一致 true"));

    // 7. Counterfactual R3 deployment badge (`COUNTERFACTUAL TAG`) verification
    await apiJson(baseUrl, "session/start", { scenario: cfReplayId });
    await apiJson(baseUrl, "session/play", { speed: 0 });
    await page.waitForFunction(
      () => document.body.innerText.includes("COUNTERFACTUAL TAG"),
      { timeout: 30000 },
    );
    const cfShotPath = path.join(screenshotDir, "p2_counterfactual_tag_1920.png");
    await page.screenshot({ path: cfShotPath, fullPage: true });

    assert.deepEqual(pageErrors, []);
    assert.deepEqual(consoleErrors, []);
    assert.deepEqual(wsErrors, []);

    const summary = {
      browser: browserVersion,
      main_replay_id: mainReplayId,
      counterfactual_replay_id: cfReplayId,
      ws_delivery: {
        rows_received: wsRowsReceived,
        batches_received: wsRecordBatches,
        utf8_bytes: wsUtf8Bytes,
        replay_wall_ms: replayWallMs,
        ws_errors: wsErrors,
      },
      scenario_selector: {
        total_options: scenarioOptions.length,
        has_main_tagged_replay: hasMainReplayInUi,
        excludes_tagless_core_deployment: !hasTaglessCoreInUi,
      },
      dom_contract: {
        mode_badges: domAudit.badges,
        features_and_units: domAudit.tlRows.map((r) => ({
          name: r.name,
          engine_unit: r.engineUnit,
          sample_raw_label: r.rawText,
        })),
        gate1_six_scorers_separated_from_5_features: true,
        source_timestamp_rendered_in_seconds_not_1970_utc: true,
        compare_table_headers: domAudit.compareHeader,
        actual_core_regimes_in_meta: meta.boundaries.core.regimes,
        ui_minor_observation_compare_header_hardcodes_k3:
          domAudit.compareHeader[1] === "CORE (K=3)" && meta.boundaries.core.regimes !== 3,
      },
      inspect_and_clocks: {
        phase2_hold_inspect: holdInspectAudit,
        episode_modal_three_clocks: episodeModalAudit,
        real_gap_vs_simulated_outage_distinguished: simulatedOutageProvenanceVerified,
        counterfactual_tag_badge_verified: true,
      },
      interactive_operations: {
        seek_target_rows_after_truncate: afterSeekRows,
        boot_before_restart: bootBeforeRestart,
        boot_after_restart: bootAfterRestart,
        ws_reconnect_after_backend_execv_verified: bootAfterRestart !== bootBeforeRestart,
        ui_checkpoint_save_and_restore_banner: restoreBanner,
        fresh_tab_ws_full_resync_footer: resyncFooter,
      },
      viewports: {
        verified_widths: [1920, 1280],
        width_1280_layout: width1280Layout,
        screenshots: [
          path.basename(live1920Path),
          path.basename(live1280Path),
          path.basename(holdShotPath),
          path.basename(cfShotPath),
        ],
      },
      browser_performance_metrics: {
        before_replay: {
          JSHeapUsedSize: metricsBefore.JSHeapUsedSize,
          JSHeapTotalSize: metricsBefore.JSHeapTotalSize,
          Nodes: metricsBefore.Nodes,
          LayoutDuration: metricsBefore.LayoutDuration,
          ScriptDuration: metricsBefore.ScriptDuration,
          TaskDuration: metricsBefore.TaskDuration,
        },
        after_34334_rows: {
          JSHeapUsedSize: metricsAfterFullReplay.JSHeapUsedSize,
          JSHeapTotalSize: metricsAfterFullReplay.JSHeapTotalSize,
          Nodes: metricsAfterFullReplay.Nodes,
          LayoutDuration: metricsAfterFullReplay.LayoutDuration,
          ScriptDuration: metricsAfterFullReplay.ScriptDuration,
          TaskDuration: metricsAfterFullReplay.TaskDuration,
        },
      },
      console_errors: consoleErrors,
      restart_window_expected_disconnect_logs: restartWindowDisconnectLogs.length,
      page_errors: pageErrors,
    };

    await fs.writeFile(path.join(outDir, "qa_g_browser.json"), JSON.stringify(summary, null, 2) + "\n");
    console.log(
      JSON.stringify({
        status: "OK",
        browser: browserVersion,
        ws_rows: wsRowsReceived,
        heap_mib_after: Number((metricsAfterFullReplay.JSHeapUsedSize / 1048576).toFixed(2)),
        ui_minor_k3_header: summary.dom_contract.ui_minor_observation_compare_header_hardcodes_k3,
      }),
    );
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
