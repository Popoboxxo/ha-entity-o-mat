/* Entity-O-Mat sidebar panel: snapshots, timeline chart, preview diff, undo. */
class EntityOMatPanel extends HTMLElement {
  set hass(hass) {
    this._hass = hass;
    if (!this._ready) {
      this._ready = true;
      this._render();
      this._load();
    }
  }

  _render() {
    this.innerHTML = `
      <style>
        .eom { padding: 16px; display: grid; gap: 14px; }
        .eom h1 { font-size: 1.4rem; margin: 0; }
        .eom .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
        .eom input, .eom select, .eom button {
          font: inherit; padding: 6px 10px; border-radius: 6px;
          border: 1px solid var(--divider-color, #ccc);
          background: var(--card-background-color, #fff); color: inherit;
        }
        .eom button { cursor: pointer; }
        .eom table { width: 100%; border-collapse: collapse; }
        .eom th, .eom td { text-align: left; padding: 6px; border-bottom: 1px solid var(--divider-color, #eee); font-size: .9rem; }
        .eom pre { max-height: 260px; overflow: auto; background: var(--secondary-background-color, #f5f5f5); padding: 8px; border-radius: 6px; }
        .eom .chart { width: 100%; height: 200px; background: var(--secondary-background-color, #fafafa); border-radius: 8px; }
        .eom .legend { font-size: .8rem; opacity: .8; display: flex; gap: 14px; }
        .eom .dot { display: inline-block; width: 10px; height: 3px; vertical-align: middle; margin-right: 4px; }
      </style>
      <div class="eom">
        <h1>Entity-O-Mat</h1>
        <div class="row">
          <input id="entity" placeholder="sensor.energy_meter" style="min-width: 260px" />
          <button id="snapshot">Snapshot</button>
          <button id="analyze">Analyze</button>
          <button id="undo">Undo last mutation</button>
        </div>
        <div class="row">
          <span>Snapshots:</span>
          <select id="snapshots"></select>
          <button id="preview">Preview restore</button>
        </div>
        <div class="row">
          <span>Simulation:</span>
          <select id="preset">
            <option value="firmware_spike">firmware_spike</option>
            <option value="meter_reset">meter_reset</option>
            <option value="hardware_swap">hardware_swap</option>
            <option value="dst_transition">dst_transition</option>
            <option value="flapping_sensor">flapping_sensor</option>
            <option value="load_test">load_test</option>
          </select>
          <button id="simStart">Start</button>
          <button id="simStop">Stop latest</button>
          <button id="simCompare">Compare latest</button>
        </div>
        <table>
          <thead><tr><th>Run</th><th>Scenario</th><th>Entities</th><th>Started</th></tr></thead>
          <tbody id="runRows"><tr><td colspan="4">No active simulation.</td></tr></tbody>
        </table>
        <div class="row">
          <button id="selSpikes">Remove spikes</button>
          <button id="selScale">Scale ×2</button>
          <button id="selDownsample">Downsample 5m</button>
          <button id="selSplice">Splice → target</button>
          <button id="selCommit">Commit sandbox</button>
          <button id="ops">Operations</button>
          <span id="selInfo">no range selected</span>
        </div>
        <div class="legend">
          <span><span class="dot" style="background:#03a9f4"></span>states</span>
          <span><span class="dot" style="background:#ff9800"></span>statistics mean</span>
          <span><span class="dot" style="background:#9e9e9e"></span>live timeline</span>
        </div>
        <svg id="chart" class="chart" viewBox="0 0 640 200" preserveAspectRatio="none"></svg>
        <table>
          <thead><tr><th>Snapshot</th><th>Entity</th><th>States</th><th>Statistics</th><th>Created</th></tr></thead>
          <tbody id="rows"></tbody>
        </table>
        <div id="diff"></div>
        <pre id="output">Ready.</pre>
      </div>`;

    this.querySelector("#snapshot").addEventListener("click", () => this._snapshot());
    this.querySelector("#analyze").addEventListener("click", () => this._analyze());
    this.querySelector("#undo").addEventListener("click", () => this._undo());
    this.querySelector("#preview").addEventListener("click", () => this._previewRestore());
    this.querySelector("#snapshots").addEventListener("change", (event) => {
      this._selection = null;
      this.querySelector("#selInfo").textContent = "no range selected";
      if (event.target.value) this._loadTimeline(event.target.value);
    });
    this.querySelector("#simStart").addEventListener("click", () => this._simStart());
    this.querySelector("#simStop").addEventListener("click", () => this._simStop());
    this.querySelector("#simCompare").addEventListener("click", () => this._simCompare());
    this.querySelector("#selSpikes").addEventListener("click", () => this._sanitize({ remove_spikes: true }));
    this.querySelector("#selScale").addEventListener("click", () => this._sanitize({ scale: 2.0 }));
    this.querySelector("#selDownsample").addEventListener("click", () => this._sanitize({ downsample_seconds: 300 }));
    this.querySelector("#selSplice").addEventListener("click", () => this._commitSandbox("splice"));
    this.querySelector("#selCommit").addEventListener("click", () => this._commitSandbox("commit_sandbox"));
    this.querySelector("#ops").addEventListener("click", () => this._operations());

    const chart = this.querySelector("#chart");
    chart.addEventListener("pointerdown", (event) => this._dragStart(event));
    chart.addEventListener("pointermove", (event) => this._dragMove(event));
    chart.addEventListener("pointerup", (event) => this._dragEnd(event));
    chart.addEventListener("pointerleave", (event) => this._dragEnd(event));
  }

  _entity() { return this.querySelector("#entity").value.trim(); }
  _print(payload) { this.querySelector("#output").textContent = JSON.stringify(payload, null, 2); }

  async _snapshot() {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "snapshot", { entity_id, dry_run: false }, undefined, true, true
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _analyze() {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "analyze", { entity_id }, undefined, true, true
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _undo() {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "undo", {}, undefined, true, true
      );
      this._print(result.response || result);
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
    ];
    this.querySelector("#diff").innerHTML = `
      <table>
        <thead><tr><th>Preview restore</th><th>Count</th></tr></thead>
        <tbody>${rows.map(([label, value]) => `<tr><td>${label}</td><td>${value}</td></tr>`).join("")}</tbody>
      </table>`;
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
    }
    this._drag = null;
    this._drawTimeline(this._timeline);
  }

  _range() {
    if (this._selection) return this._selection;
    return {
      start: this._timeline.window.start,
      end: this._timeline.window.end,
    };
  }

  async _sanitize(options) {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    const range = this._range();
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "sanitize",
        { entity_id, start: range.start, end: range.end, dry_run: false,
          confirm_write: true, ...options },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _commitSandbox(service) {
    const target = this._entity();
    const source = this.querySelector("#snapshots").value;
    if (!target || !source) {
      return this._print({ error: "target entity and source snapshot required" });
    }
    const range = this._range();
    try {
      const result = await this._hass.callService(
        "entity_o_mat", service,
        { snapshot_id: source, entity_id: target, start: range.start,
          end: range.end, strategy: "overwrite", dry_run: false,
          confirm_write: true },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _operations() {
    const entity_id = this._entity();
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "operations", entity_id ? { entity_id } : {},
        undefined, true, true,
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _simStart() {
    const preset = this.querySelector("#preset").value;
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate",
        { action: "start", preset, seed: 42, dry_run: false, confirm_write: true },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._loadRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _simStop() {
    const run = (this._runs || [])[(this._runs || []).length - 1];
    if (!run) return this._print({ error: "no active simulation" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "stop", run_id: run.run_id },
        undefined, true, true,
      );
      this._print(result.response || result);
      await this._loadRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _simCompare() {
    const run = (this._runs || [])[(this._runs || []).length - 1];
    if (!run) return this._print({ error: "no active simulation" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "compare", run_id: run.run_id },
        undefined, true, true,
      );
      this._print(result.response || result);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _loadRuns() {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "simulate", { action: "query" }, undefined, true, true,
      );
      this._runs = (result.response || result).runs || [];
      this.querySelector("#runRows").innerHTML = this._runs.map((run) => `
        <tr>
          <td>${run.run_id}</td>
          <td>${run.scenario}</td>
          <td>${run.entity_ids.length}</td>
          <td>${run.started_at}</td>
        </tr>`).join("") || "<tr><td colspan='4'>No active simulation.</td></tr>";
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _load() {
    try {
      const snapshots = await this._hass.callWS({ type: "entity_o_mat/list_snapshots" });
      this.querySelector("#rows").innerHTML = snapshots.map((item) => `
        <tr>
          <td title="${item.snapshot_id}">${item.snapshot_id.slice(0, 12)}…</td>
          <td>${item.entity_id}</td>
          <td>${item.counts.states}</td>
          <td>${item.counts.statistics}</td>
          <td>${item.created_at}</td>
        </tr>`).join("") || "<tr><td colspan='5'>No snapshots yet.</td></tr>";
      const select = this.querySelector("#snapshots");
      select.innerHTML = snapshots
        .map((item) => `<option value="${item.snapshot_id}">${item.entity_id} · ${item.snapshot_id.slice(0, 8)}</option>`)
        .join("");
      if (snapshots.length) {
        const input = this.querySelector("#entity");
        if (!input.value.trim()) input.value = snapshots[snapshots.length - 1].entity_id;
        await this._loadTimeline(snapshots[snapshots.length - 1].snapshot_id);
      }
      await this._loadRuns();
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _loadTimeline(snapshotId) {
    try {
      const data = await this._hass.callWS({
        type: "entity_o_mat/timeline", snapshot_id: snapshotId, max_points: 400,
      });
      this._timeline = data;
      this._liveTimeline = null;
      await this._loadLiveOverlay();
      this._drawTimeline(this._timeline);
    } catch (err) { this._print({ error: String(err) }); }
  }

  async _loadLiveOverlay() {
    const entity_id = this._entity();
    if (!entity_id || !this._timeline || !this._timeline.window) {
      this._liveTimeline = null;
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
  }

  _drawTimeline(data, drag = null) {
    this._timeline = data || this._timeline;
    data = this._timeline;
    const svg = this.querySelector("#chart");
    const points = data.points || [];
    const stats = (data.statistics || []).filter((row) => row.mean !== null);
    if (points.length < 2 && stats.length < 2) {
      svg.innerHTML = `<text x="20" y="100" fill="currentColor" opacity="0.5">No numeric timeline data.</text>`;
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
      const y = 190 - ((value - min) / span) * 180;
      return `${index === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");
    let selection = "";
    if (drag) {
      const left = Math.min(drag.x0, drag.x1);
      const width = Math.abs(drag.x1 - drag.x0);
      selection = `<rect x="${left}" y="0" width="${width}" height="200" fill="#03a9f4" opacity="0.15" />`;
    } else if (this._selection && points.length >= 2) {
      const toX = (ts) => {
        const index = Math.max(0, points.findIndex((point) => point.ts >= ts));
        return 10 + (index / Math.max(points.length - 1, 1)) * 620;
      };
      const left = toX(this._selection.start);
      const right = toX(this._selection.end);
      selection = `<rect x="${Math.min(left, right)}" y="0" width="${Math.abs(right - left)}" height="200" fill="#03a9f4" opacity="0.15" />`;
    }
    svg.innerHTML = series.map((s) => `
      <path d="${path(s.values)}" fill="none" stroke="${s.color}" stroke-width="2" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""} />
    `).join("") + selection + `
      <text x="12" y="14" fill="currentColor" opacity="0.6" font-size="11">${max.toFixed(2)}</text>
      <text x="12" y="196" fill="currentColor" opacity="0.6" font-size="11">${min.toFixed(2)}</text>`;
  }
}

customElements.define("entity-o-mat-panel", EntityOMatPanel);
