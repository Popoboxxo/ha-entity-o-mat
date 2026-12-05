/* Entity-O-Mat sidebar panel: tabbed toolbox with a shared timeline. */
class EntityOMatPanel extends HTMLElement {
  set hass(hass) {
    this._hass = hass;
    if (!this._ready) {
      this._ready = true;
      this._simConfigs = [];
      this._presets = {};
      this._render();
      this._load();
    }
  }

  _render() {
    this.innerHTML = `
      <style>
        .eom { padding: 16px; display: grid; gap: 12px; }
        .eom h1 { font-size: 1.4rem; margin: 0; }
        .eom h2 { font-size: 1rem; margin: 8px 0 0; }
        .eom .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
        .eom .hint { font-size: .8rem; opacity: .7; }
        .eom input, .eom select, .eom button {
          font: inherit; padding: 6px 10px; border-radius: 6px;
          border: 1px solid var(--divider-color, #ccc);
          background: var(--card-background-color, #fff); color: inherit;
        }
        .eom input[type=checkbox] { width: auto; }
        .eom button { cursor: pointer; }
        .eom button.active { background: var(--primary-color, #03a9f4); color: #fff; }
        .eom table { width: 100%; border-collapse: collapse; }
        .eom th, .eom td { text-align: left; padding: 6px; border-bottom: 1px solid var(--divider-color, #eee); font-size: .88rem; vertical-align: middle; }
        .eom pre { max-height: 260px; overflow: auto; background: var(--secondary-background-color, #f5f5f5); padding: 8px; border-radius: 6px; white-space: pre-wrap; }
        .eom .chart { width: 100%; height: 190px; background: var(--secondary-background-color, #fafafa); border-radius: 8px; touch-action: none; }
        .eom .legend { font-size: .8rem; opacity: .8; display: flex; gap: 14px; flex-wrap: wrap; }
        .eom .dot { display: inline-block; width: 10px; height: 3px; vertical-align: middle; margin-right: 4px; }
        .eom .tabs { display: flex; gap: 6px; flex-wrap: wrap; border-bottom: 1px solid var(--divider-color, #ddd); padding-bottom: 8px; }
        .eom .panel { display: grid; gap: 10px; }
        .eom .panel[hidden] { display: none; }
        .eom .card { border: 1px solid var(--divider-color, #ddd); border-radius: 8px; padding: 10px; display: grid; gap: 8px; }
        .eom .simrow input[type=text], .eom .simrow input[type=number] { width: 100%; box-sizing: border-box; }
        .eom .simrow td { padding: 3px; }
        .eom .small { font-size: .8rem; opacity: .75; }
      </style>
      <div class="eom">
        <h1>Entity-O-Mat</h1>

        <div class="row">
          <input id="entity" placeholder="sensor.energy_meter" style="min-width: 240px" />
          <span>Snapshot:</span>
          <select id="snapshots"></select>
          <button id="refresh">Refresh</button>
          <span id="selInfo" class="hint">no range selected</span>
        </div>

        <div class="legend">
          <span><span class="dot" style="background:#03a9f4"></span>states</span>
          <span><span class="dot" style="background:#ff9800"></span>statistics mean</span>
          <span><span class="dot" style="background:#9e9e9e"></span>live timeline</span>
          <span class="hint">Drag on the chart to select a range.</span>
        </div>
        <svg id="chart" class="chart" viewBox="0 0 640 190" preserveAspectRatio="none"></svg>

        <div class="tabs" id="tabs">
          <button data-tab="snapshot" class="active">Snapshot</button>
          <button data-tab="restore">Restore</button>
          <button data-tab="splice">Splice</button>
          <button data-tab="sanitize">Sanitize</button>
          <button data-tab="clone">Clone</button>
          <button data-tab="analyze">Analyze</button>
          <button data-tab="simulation">Simulation</button>
          <button data-tab="operations">Operations</button>
        </div>

        <section class="panel" data-panel="snapshot">
          <div class="row">
            <label>Start <input id="snapStart" placeholder="auto" /></label>
            <label>End <input id="snapEnd" placeholder="auto" /></label>
            <label><input id="snapDry" type="checkbox" /> dry run</label>
            <button id="snapshot">Create snapshot</button>
          </div>
          <div class="hint">Empty start/end uses the selected chart range or the current window.</div>
        </section>

        <section class="panel" data-panel="restore" hidden>
          <div class="row">
            <label>Target <input id="restoreTarget" placeholder="empty = snapshot entity" /></label>
            <label>Strategy
              <select id="restoreStrategy">
                <option value="strict">strict</option>
                <option value="gap_fill">gap_fill</option>
                <option value="overwrite">overwrite</option>
                <option value="additive">additive</option>
              </select>
            </label>
            <label><input id="restoreConfirm" type="checkbox" /> write</label>
            <button id="previewRestore">Preview</button>
            <button id="restore">Restore</button>
            <button id="undo">Undo last</button>
          </div>
          <div id="diff"></div>
        </section>

        <section class="panel" data-panel="splice" hidden>
          <div class="row">
            <label>Target <input id="spliceTarget" placeholder="empty = snapshot entity" /></label>
            <label>Strategy
              <select id="spliceStrategy">
                <option value="gap_fill">gap_fill</option>
                <option value="overwrite">overwrite</option>
                <option value="additive">additive</option>
              </select>
            </label>
            <label><input id="spliceConvert" type="checkbox" checked /> convert units</label>
            <label><input id="spliceConfirm" type="checkbox" /> write</label>
            <button id="splicePreview">Preview</button>
            <button id="spliceApply">Splice</button>
          </div>
          <div class="row">
            <button id="commitSandbox">Commit selected snapshot as sandbox</button>
            <span class="hint">Merges the selected snapshot onto the target with the chosen strategy.</span>
          </div>
        </section>

        <section class="panel" data-panel="sanitize" hidden>
          <div class="row">
            <label><input id="sanSpikes" type="checkbox" checked /> remove spikes</label>
            <label><input id="sanDropouts" type="checkbox" checked /> remove dropouts</label>
            <label>Scale <input id="sanScale" type="number" step="0.1" placeholder="1.0" style="width:90px" /></label>
            <label>Downsample s <input id="sanDown" type="number" step="10" placeholder="300" style="width:100px" /></label>
            <label><input id="sanRecal" type="checkbox" /> recalibrate sum</label>
            <label><input id="sanConfirm" type="checkbox" /> write</label>
            <button id="sanPreview">Preview</button>
            <button id="sanApply">Sanitize</button>
          </div>
        </section>

        <section class="panel" data-panel="clone" hidden>
          <div class="row">
            <label>Target <input id="cloneTarget" placeholder="sensor.energy_copy" /></label>
            <label>Name <input id="cloneName" placeholder="optional" /></label>
            <label><input id="cloneLive" type="checkbox" checked /> live entity</label>
            <label><input id="cloneConfirm" type="checkbox" /> write</label>
            <button id="clone">Clone snapshot</button>
          </div>
        </section>

        <section class="panel" data-panel="analyze" hidden>
          <div class="row">
            <label>Gap factor <input id="gapFactor" type="number" step="0.5" value="3" style="width:80px" /></label>
            <button id="analyze">Analyze</button>
          </div>
        </section>

        <section class="panel" data-panel="simulation" hidden>
          <div class="row">
            <span>Preset:</span>
            <select id="presetSelect"></select>
            <button id="loadPreset">Load</button>
            <label>Start <input id="simStartTs" placeholder="last 2h" /></label>
            <label>End <input id="simEndTs" placeholder="now" /></label>
            <label>Seed <input id="simSeed" type="number" value="42" style="width:80px" /></label>
            <label><input id="simLive" type="checkbox" checked /> live entities</label>
            <label><input id="simConfirm" type="checkbox" checked /> write</label>
            <button id="simStart">Start simulation</button>
            <button id="simAdd">Add entity</button>
          </div>
          <div class="hint">Each row is one simulated entity. The checkbox enables or disables it for this run.</div>
          <table>
            <thead><tr>
              <th>On</th><th>Entity id</th><th>Type</th><th>Behavior</th><th>Unit</th>
              <th>Device class</th><th>Base</th><th>Amplitude</th><th>Resolution</th><th></th>
            </tr></thead>
            <tbody id="simConfigRows"><tr><td colspan="10">No entities configured.</td></tr></tbody>
          </table>
          <h2>Active runs</h2>
          <div id="simRuns" class="card"><span class="small">No active simulation.</span></div>
        </section>

        <section class="panel" data-panel="operations" hidden>
          <div class="row">
            <label>Limit <input id="opsLimit" type="number" value="100" style="width:90px" /></label>
            <button id="ops">Load operations</button>
          </div>
        </section>

        <pre id="output">Ready.</pre>
      </div>`;

    this.querySelector("#tabs").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-tab]");
      if (button) this._switchTab(button.dataset.tab);
    });
    this.querySelector("#snapshots").addEventListener("change", (event) => {
      this._selection = null;
      this.querySelector("#selInfo").textContent = "no range selected";
      this.querySelector("#snapStart").value = "";
      this.querySelector("#snapEnd").value = "";
      if (event.target.value) this._loadTimeline(event.target.value);
    });
    this.querySelector("#entity").addEventListener("change", () => this._refreshLive());
    this.querySelector("#refresh").addEventListener("click", () => this._load());

    this.querySelector("#snapshot").addEventListener("click", () => this._snapshot());
    this.querySelector("#previewRestore").addEventListener("click", () => this._previewRestore());
    this.querySelector("#restore").addEventListener("click", () => this._restore());
    this.querySelector("#undo").addEventListener("click", () => this._undo());
    this.querySelector("#splicePreview").addEventListener("click", () => this._splice(false));
    this.querySelector("#spliceApply").addEventListener("click", () => this._splice(true));
    this.querySelector("#commitSandbox").addEventListener("click", () => this._commitSandbox());
    this.querySelector("#sanPreview").addEventListener("click", () => this._sanitize(false));
    this.querySelector("#sanApply").addEventListener("click", () => this._sanitize(true));
    this.querySelector("#clone").addEventListener("click", () => this._clone());
    this.querySelector("#analyze").addEventListener("click", () => this._analyze());
    this.querySelector("#loadPreset").addEventListener("click", () => this._simFromPreset());
    this.querySelector("#simAdd").addEventListener("click", () => this._simAddRow());
    this.querySelector("#simStart").addEventListener("click", () => this._simStart());
    this.querySelector("#simConfigRows").addEventListener("input", (event) => this._simEdit(event));
    this.querySelector("#simConfigRows").addEventListener("change", (event) => this._simEdit(event));
    this.querySelector("#ops").addEventListener("click", () => this._operations());

    const chart = this.querySelector("#chart");
    chart.addEventListener("pointerdown", (event) => this._dragStart(event));
    chart.addEventListener("pointermove", (event) => this._dragMove(event));
    chart.addEventListener("pointerup", (event) => this._dragEnd(event));
    chart.addEventListener("pointerleave", (event) => this._dragEnd(event));
  }

  _switchTab(name) {
    for (const button of this.querySelectorAll("#tabs button")) {
      button.classList.toggle("active", button.dataset.tab === name);
    }
    for (const panel of this.querySelectorAll("[data-panel]")) {
      panel.hidden = panel.dataset.panel !== name;
    }
  }

  _entity() { return this.querySelector("#entity").value.trim(); }
  _print(payload) { this.querySelector("#output").textContent = JSON.stringify(payload, null, 2); }

  _window(startId, endId) {
    const start = startId ? this.querySelector(startId).value.trim() : "";
    const end = endId ? this.querySelector(endId).value.trim() : "";
    if (start && end) return { start, end };
    return this._range();
  }

  async _load() {
    try {
      const snapshots = await this._hass.callWS({ type: "entity_o_mat/list_snapshots" });
      const select = this.querySelector("#snapshots");
      select.innerHTML = snapshots
        .map((item) => `<option value="${item.snapshot_id}">${item.entity_id} · ${item.snapshot_id.slice(0, 8)}</option>`)
        .join("");
      const rows = this.querySelector("#rows");
      if (rows) rows.innerHTML = "";
      if (snapshots.length) {
        const input = this.querySelector("#entity");
        if (!input.value.trim()) input.value = snapshots[snapshots.length - 1].entity_id;
        select.value = snapshots[snapshots.length - 1].snapshot_id;
        await this._loadTimeline(snapshots[snapshots.length - 1].snapshot_id);
      } else {
        this._drawTimeline({ points: [], statistics: [], window: {} });
      }
      await Promise.all([this._loadRuns(), this._loadPresets()]);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _loadTimeline(snapshotId) {
    try {
      const data = await this._hass.callWS({
        type: "entity_o_mat/timeline", snapshot_id: snapshotId, max_points: 400,
      });
      this._timeline = data;
      this._liveTimeline = null;
      await this._refreshLive();
      this._drawTimeline(this._timeline);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _refreshLive() {
    const entity_id = this._entity();
    if (!entity_id || !this._timeline || !this._timeline.window) {
      this._liveTimeline = null;
      this._drawTimeline(this._timeline);
      return;
    }
    try {
      this._liveTimeline = await this._hass.callWS({
        type: "entity_o_mat/timeline",
        entity_id,
        start: this._timeline.window.start,
        end: this._timeline.window.end,
        max_points: 400,
      });
    } catch (err) {
      this._liveTimeline = null;
    }
    this._drawTimeline(this._timeline);
  }

  _drawTimeline(data, drag = null) {
    this._timeline = data || this._timeline;
    data = this._timeline;
    const svg = this.querySelector("#chart");
    const points = data.points || [];
    const stats = (data.statistics || []).filter((row) => row.mean !== null);
    if (points.length < 2 && stats.length < 2) {
      svg.innerHTML = `<text x="20" y="95" fill="currentColor" opacity="0.5">No numeric timeline data.</text>`;
      return;
    }
    const series = [];
    if (points.length) series.push({ values: points.map((p) => p.value), color: "#03a9f4", dash: "" });
    if (stats.length) series.push({ values: stats.map((s) => s.mean), color: "#ff9800", dash: "" });
    const livePoints = (this._liveTimeline && this._liveTimeline.points) || [];
    if (livePoints.length) {
      series.push({ values: livePoints.map((p) => p.value), color: "#9e9e9e", dash: "4 3" });
    }
    const all = series.flatMap((s) => s.values);
    const min = Math.min(...all);
    const max = Math.max(...all);
    const span = max - min || 1;
    const path = (values) => values.map((value, index) => {
      const x = 10 + (index / Math.max(values.length - 1, 1)) * 620;
      const y = 180 - ((value - min) / span) * 165;
      return `${index === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");
    let selection = "";
    if (drag) {
      const left = Math.min(drag.x0, drag.x1);
      const width = Math.abs(drag.x1 - drag.x0);
      selection = `<rect x="${left}" y="0" width="${width}" height="190" fill="#03a9f4" opacity="0.15" />`;
    } else if (this._selection && points.length >= 2) {
      const toX = (ts) => {
        const index = Math.max(0, points.findIndex((point) => point.ts >= ts));
        return 10 + (index / Math.max(points.length - 1, 1)) * 620;
      };
      const left = toX(this._selection.start);
      const right = toX(this._selection.end);
      selection = `<rect x="${Math.min(left, right)}" y="0" width="${Math.abs(right - left)}" height="190" fill="#03a9f4" opacity="0.15" />`;
    }
    svg.innerHTML = series.map((s) => `
      <path d="${path(s.values)}" fill="none" stroke="${s.color}" stroke-width="2" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""} />
    `).join("") + selection + `
      <text x="12" y="14" fill="currentColor" opacity="0.6" font-size="11">${max.toFixed(2)}</text>
      <text x="12" y="186" fill="currentColor" opacity="0.6" font-size="11">${min.toFixed(2)}</text>`;
  }

  _chartX(event) {
    const rect = this.querySelector("#chart").getBoundingClientRect();
    const x = ((event.clientX - rect.left) / rect.width) * 640;
    return Math.max(10, Math.min(630, x));
  }

  _dragStart(event) {
    const points = (this._timeline && this._timeline.points) || [];
    if (points.length < 2) return;
    this._drag = { x0: this._chartX(event), x1: this._chartX(event) };
    this._drawTimeline(this._timeline, this._drag);
  }

  _dragMove(event) {
    if (!this._drag) return;
    this._drag.x1 = this._chartX(event);
    this._drawTimeline(this._timeline, this._drag);
  }

  _dragEnd() {
    if (!this._drag) return;
    const points = (this._timeline && this._timeline.points) || [];
    if (points.length >= 2) {
      const toIndex = (x) => Math.round(((x - 10) / 620) * (points.length - 1));
      const a = Math.max(0, Math.min(points.length - 1, toIndex(this._drag.x0)));
      const b = Math.max(0, Math.min(points.length - 1, toIndex(this._drag.x1)));
      const start = points[Math.min(a, b)].ts;
      const end = points[Math.max(a, b)].ts;
      this._selection = { start, end };
      this.querySelector("#selInfo").textContent = `${start} → ${end}`;
      const snapStart = this.querySelector("#snapStart");
      const snapEnd = this.querySelector("#snapEnd");
      if (snapStart) snapStart.value = start;
      if (snapEnd) snapEnd.value = end;
    }
    this._drag = null;
    this._drawTimeline(this._timeline);
  }

  _range() {
    if (this._selection) return this._selection;
    const window = (this._timeline && this._timeline.window) || {};
    return { start: window.start, end: window.end };
  }

  async _snapshot() {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    const range = this._window("#snapStart", "#snapEnd");
    const payload = { entity_id, dry_run: this.querySelector("#snapDry").checked };
    if (range.start) payload.start = range.start;
    if (range.end) payload.end = range.end;
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "snapshot", payload,
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _previewRestore() {
    const snapshot_id = this.querySelector("#snapshots").value;
    if (!snapshot_id) return this._print({ error: "no snapshot selected" });
    try {
      const result = await this._hass.callWS({
        type: "entity_o_mat/preview", action: "restore", data: { snapshot_id },
      });
      this._renderDiff(result);
      this._print(result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  _renderDiff(result) {
    const diff = result.diff || {};
    const rows = [
      ["States added", diff.states_added ?? 0],
      ["States removed", diff.states_removed ?? 0],
      ["States changed", diff.states_changed ?? 0],
      ["Statistics added", diff.statistics_added ?? 0],
      ["Statistics removed", diff.statistics_removed ?? 0],
      ["Statistics changed", diff.statistics_changed ?? 0],
      ["Short-term added", diff.short_term_added ?? 0],
      ["Short-term changed", diff.short_term_changed ?? 0],
    ];
    this.querySelector("#diff").innerHTML = `
      <table>
        <thead><tr><th>Preview</th><th>Count</th></tr></thead>
        <tbody>${rows.map(([label, value]) => `<tr><td>${label}</td><td>${value}</td></tr>`).join("")}</tbody>
      </table>`;
  }

  async _restore() {
    const snapshot_id = this.querySelector("#snapshots").value;
    if (!snapshot_id) return this._print({ error: "no snapshot selected" });
    const target = this.querySelector("#restoreTarget").value.trim();
    const strategy = this.querySelector("#restoreStrategy").value;
    const write = this.querySelector("#restoreConfirm").checked;
    try {
      const payload = {
        snapshot_id, strategy, dry_run: !write, confirm_write: write,
      };
      if (target) payload.entity_id = target;
      const result = await this._hass.callService(
        "entity_o_mat", "restore", payload, undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _splice(write) {
    const snapshot_id = this.querySelector("#snapshots").value;
    if (!snapshot_id) return this._print({ error: "no snapshot selected" });
    const target = this.querySelector("#spliceTarget").value.trim();
    const range = this._range();
    try {
      const payload = {
        snapshot_id,
        strategy: this.querySelector("#spliceStrategy").value,
        convert_units: this.querySelector("#spliceConvert").checked,
        dry_run: !write,
        confirm_write: write,
      };
      if (range.start) payload.start = range.start;
      if (range.end) payload.end = range.end;
      if (target) payload.entity_id = target;
      const result = await this._hass.callService(
        "entity_o_mat", "splice", payload, undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _commitSandbox() {
    const snapshot_id = this.querySelector("#snapshots").value;
    const target = this.querySelector("#spliceTarget").value.trim() || this._entity();
    if (!snapshot_id || !target) {
      return this._print({ error: "target entity and snapshot required" });
    }
    const range = this._range();
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "commit_sandbox",
        {
          snapshot_id, entity_id: target,
          strategy: this.querySelector("#spliceStrategy").value,
          dry_run: !this.querySelector("#spliceConfirm").checked,
          confirm_write: this.querySelector("#spliceConfirm").checked,
          ...(range.start ? { start: range.start } : {}),
          ...(range.end ? { end: range.end } : {}),
        },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _sanitize(write) {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    const range = this._range();
    const scale = this.querySelector("#sanScale").value;
    const downsample = this.querySelector("#sanDown").value;
    try {
      const payload = {
        entity_id,
        remove_spikes: this.querySelector("#sanSpikes").checked,
        remove_dropouts: this.querySelector("#sanDropouts").checked,
        recalibrate_sum: this.querySelector("#sanRecal").checked,
        dry_run: !write,
        confirm_write: write,
      };
      if (range.start) payload.start = range.start;
      if (range.end) payload.end = range.end;
      if (scale) payload.scale = Number(scale);
      if (downsample) payload.downsample_seconds = Number(downsample);
      const result = await this._hass.callService(
        "entity_o_mat", "sanitize", payload, undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _clone() {
    const snapshot_id = this.querySelector("#snapshots").value;
    if (!snapshot_id) return this._print({ error: "no snapshot selected" });
    const target = this.querySelector("#cloneTarget").value.trim();
    if (!target) return this._print({ error: "clone target entity missing" });
    const write = this.querySelector("#cloneConfirm").checked;
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "clone",
        {
          snapshot_id, entity_id: target, name: this.querySelector("#cloneName").value || undefined,
          write_state: this.querySelector("#cloneLive").checked,
          dry_run: !write, confirm_write: write,
        },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _analyze() {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    const range = this._range();
    try {
      const payload = {
        entity_id,
        gap_factor: Number(this.querySelector("#gapFactor").value) || 3,
      };
      if (range.start) payload.start = range.start;
      if (range.end) payload.end = range.end;
      const result = await this._hass.callService(
        "entity_o_mat", "analyze", payload,
        undefined, true, true,
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _undo() {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "undo", {}, undefined, true, true,
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _operations() {
    const entity_id = this._entity();
    const limit = Number(this.querySelector("#opsLimit").value) || 100;
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "operations",
        entity_id ? { entity_id, limit } : { limit },
        undefined, true, true,
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _loadPresets() {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "presets" }, undefined, true, true,
      );
      const presets = (result.response || result).presets || {};
      this._presets = presets;
      const select = this.querySelector("#presetSelect");
      select.innerHTML = Object.keys(presets)
        .map((name) => `<option value="${name}">${name}</option>`)
        .join("");
    } catch (err) { this._print({ error: String(err) }); }
  }

  _simFromPreset() {
    const name = this.querySelector("#presetSelect").value;
    const preset = this._presets[name];
    if (!preset) return this._print({ error: "no preset loaded" });
    this._simConfigs = preset.entities.map((item) => {
      const signal = item.signal || {};
      let behavior = "";
      if ((signal.spikes || []).length) behavior = "spike";
      else if ((signal.reset_at || []).length) behavior = "reset";
      else if ((signal.dropouts || []).length) behavior = "dropout";
      else if (signal.on_probability !== undefined) behavior = "flapping";
      return {
        id: item.id,
        type: item.type || "sensor",
        device_class: item.device_class || "",
        unit: item.unit || "",
        behavior,
        base: signal.base ?? 100,
        amplitude: signal.daily_amplitude ?? 10,
        resolution: signal.resolution || "30s",
        enabled: item.enabled !== false,
      };
    });
    this._simRenderRows();
  }

  _simAddRow() {
    this._simConfigs.push({
      id: `sensor.sim_entity_${this._simConfigs.length + 1}`,
      type: "sensor",
      device_class: "power",
      unit: "W",
      behavior: "",
      base: 100,
      amplitude: 10,
      resolution: "30s",
      enabled: true,
    });
    this._simRenderRows();
  }

  _simRemoveRow(index) {
    this._simConfigs.splice(index, 1);
    this._simRenderRows();
  }

  _simEdit(event) {
    const target = event.target;
    const index = Number(target.dataset.index);
    const field = target.dataset.field;
    if (Number.isNaN(index) || !field || !this._simConfigs[index]) return;
    this._simConfigs[index][field] = target.type === "checkbox" ? target.checked : target.value;
  }

  _simRenderRows() {
    const body = this.querySelector("#simConfigRows");
    if (!this._simConfigs.length) {
      body.innerHTML = `<tr><td colspan="10">No entities configured.</td></tr>`;
      return;
    }
    const types = ["sensor", "binary_sensor", "switch", "light", "fan", "climate", "cover", "number", "counter", "device_tracker"];
    const behaviors = ["", "spike", "reset", "dropout", "flapping"];
    body.innerHTML = this._simConfigs.map((item, index) => `
      <tr class="simrow">
        <td><input type="checkbox" data-index="${index}" data-field="enabled" ${item.enabled ? "checked" : ""} /></td>
        <td><input type="text" data-index="${index}" data-field="id" value="${item.id}" /></td>
        <td><select data-index="${index}" data-field="type">${types.map((type) => `<option value="${type}" ${type === item.type ? "selected" : ""}>${type}</option>`).join("")}</select></td>
        <td><select data-index="${index}" data-field="behavior">${behaviors.map((behavior) => `<option value="${behavior}" ${behavior === item.behavior ? "selected" : ""}>${behavior || "none"}</option>`).join("")}</select></td>
        <td><input type="text" data-index="${index}" data-field="unit" value="${item.unit || ""}" style="width:70px" /></td>
        <td><input type="text" data-index="${index}" data-field="device_class" value="${item.device_class || ""}" style="width:110px" /></td>
        <td><input type="number" data-index="${index}" data-field="base" value="${item.base}" style="width:80px" /></td>
        <td><input type="number" data-index="${index}" data-field="amplitude" value="${item.amplitude}" style="width:80px" /></td>
        <td><input type="text" data-index="${index}" data-field="resolution" value="${item.resolution}" style="width:70px" /></td>
        <td><button data-remove="${index}">×</button></td>
      </tr>`).join("");
    for (const button of body.querySelectorAll("button[data-remove]")) {
      button.addEventListener("click", (event) => {
        event.preventDefault();
        this._simRemoveRow(Number(button.dataset.remove));
      });
    }
  }

  _simPayload() {
    const entities = this._simConfigs.map((item) => ({
      id: item.id,
      type: item.type,
      device_class: item.device_class || null,
      unit: item.unit || null,
      enabled: Boolean(item.enabled),
      behavior: item.behavior || "",
      signal: {
        resolution: item.resolution || "30s",
        base: Number(item.base) || 100,
        daily_amplitude: Number(item.amplitude) || 10,
        noise_sigma: 2,
      },
    }));
    const payload = {
      action: "start",
      entities,
      seed: Number(this.querySelector("#simSeed").value) || 42,
      write_state: this.querySelector("#simLive").checked,
      dry_run: !this.querySelector("#simConfirm").checked,
      confirm_write: this.querySelector("#simConfirm").checked,
    };
    const start = this.querySelector("#simStartTs").value.trim();
    const end = this.querySelector("#simEndTs").value.trim();
    if (start) payload.start = start;
    if (end) payload.end = end;
    return payload;
  }

  async _simStart() {
    if (!this._simConfigs.length) return this._print({ error: "add at least one entity" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", this._simPayload(), undefined, true, true,
      );
      this._print(result.response || result);
      await this._loadRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _simStop(runId) {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "stop", run_id: runId },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._loadRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _simCompare(runId) {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "compare", run_id: runId },
        undefined, true, true,
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _simToggle(runId, entityId, enabled) {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate",
        { action: "toggle_entity", run_id: runId, entity_id: entityId, enabled },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._loadRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _loadRuns() {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "query" }, undefined, true, true,
      );
      this._runs = (result.response || result).runs || [];
      this._renderRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  _renderRuns() {
    const container = this.querySelector("#simRuns");
    if (!this._runs.length) {
      container.innerHTML = `<span class="small">No active simulation.</span>`;
      return;
    }
    container.innerHTML = this._runs.map((run) => {
      const active = new Set(run.entity_ids || []);
      const configs = run.entity_configs || [];
      const rows = configs.map((config) => `
        <tr>
          <td><input type="checkbox" data-run="${run.run_id}" data-entity="${config.entity_id}" ${active.has(config.entity_id) ? "checked" : ""} /></td>
          <td>${config.entity_id}</td>
          <td>${config.type || ""}</td>
          <td>${config.enabled ? "configured" : "off"}</td>
        </tr>`).join("");
      return `
        <div class="card">
          <div class="row">
            <strong>${run.scenario}</strong>
            <span class="small">run ${run.run_id} · ${run.started_at}</span>
            <button data-stop="${run.run_id}">Stop</button>
            <button data-compare="${run.run_id}">Compare</button>
          </div>
          <table>
            <thead><tr><th>On</th><th>Entity</th><th>Type</th><th>State</th></tr></thead>
            <tbody>${rows || `<tr><td colspan="4">No per-entity config stored (older run).</td></tr>`}</tbody>
          </table>
        </div>`;
    }).join("");
    for (const button of container.querySelectorAll("button[data-stop]")) {
      button.addEventListener("click", () => this._simStop(button.dataset.stop));
    }
    for (const button of container.querySelectorAll("button[data-compare]")) {
      button.addEventListener("click", () => this._simCompare(button.dataset.compare));
    }
    for (const box of container.querySelectorAll("input[data-run]")) {
      box.addEventListener("change", () => this._simToggle(box.dataset.run, box.dataset.entity, box.checked));
    }
  }
}

customElements.define("entity-o-mat-panel", EntityOMatPanel);
