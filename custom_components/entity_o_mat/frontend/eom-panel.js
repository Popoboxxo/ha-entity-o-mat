/* Entity-O-Mat sidebar panel (Phase 5).
 * Plain web component: snapshots list, analyze, dry-run restore and undo.
 * All writes stay behind the service gates (dry_run / confirm_write).
 */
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
        .eom { padding: 16px; display: grid; gap: 12px; }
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
        .eom pre { max-height: 320px; overflow: auto; background: var(--secondary-background-color, #f5f5f5); padding: 8px; border-radius: 6px; }
      </style>
      <div class="eom">
        <h1>Entity-O-Mat</h1>
        <div class="row">
          <input id="entity" placeholder="sensor.energy_meter" style="min-width: 260px" />
          <button id="snapshot">Snapshot</button>
          <button id="analyze">Analyze</button>
          <button id="undo">Undo last restore</button>
        </div>
        <div class="row">
          <span>Snapshots:</span>
          <select id="snapshots"></select>
          <button id="preview">Preview restore</button>
        </div>
        <table>
          <thead><tr><th>Snapshot</th><th>Entity</th><th>States</th><th>Statistics</th><th>Created</th></tr></thead>
          <tbody id="rows"></tbody>
        </table>
        <pre id="output">Ready.</pre>
      </div>`;

    this.querySelector("#snapshot").addEventListener("click", () => this._snapshot());
    this.querySelector("#analyze").addEventListener("click", () => this._analyze());
    this.querySelector("#undo").addEventListener("click", () => this._undo());
    this.querySelector("#preview").addEventListener("click", () => this._previewRestore());
  }

  _entity() {
    return this.querySelector("#entity").value.trim();
  }

  _print(payload) {
    this.querySelector("#output").textContent = JSON.stringify(payload, null, 2);
  }

  async _snapshot() {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "snapshot", { entity_id, dry_run: false }, undefined, true, true
      );
      this._print(result.response || result);
      await this._load();
    } catch (err) {
      this._print({ error: String(err) });
    }
  }

  async _analyze() {
    const entity_id = this._entity();
    if (!entity_id) return this._print({ error: "entity id missing" });
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "analyze", { entity_id }, undefined, true, true
      );
      this._print(result.response || result);
    } catch (err) {
      this._print({ error: String(err) });
    }
  }

  async _undo() {
    try {
      const result = await this._hass.callService(
        "entity_o_mat", "undo", {}, undefined, true, true
      );
      this._print(result.response || result);
    } catch (err) {
      this._print({ error: String(err) });
    }
  }

  async _previewRestore() {
    const selector = this.querySelector("#snapshots");
    const snapshot_id = selector.value;
    if (!snapshot_id) return this._print({ error: "no snapshot selected" });
    try {
      const result = await this._hass.callWS({
        type: "entity_o_mat/preview",
        action: "restore",
        data: { snapshot_id },
      });
      this._print(result);
    } catch (err) {
      this._print({ error: String(err) });
    }
  }

  async _load() {
    try {
      const snapshots = await this._hass.callWS({ type: "entity_o_mat/list_snapshots" });
      const rows = snapshots.map((item) => `
        <tr>
          <td title="${item.snapshot_id}">${item.snapshot_id.slice(0, 12)}…</td>
          <td>${item.entity_id}</td>
          <td>${item.counts.states}</td>
          <td>${item.counts.statistics}</td>
          <td>${item.created_at}</td>
        </tr>`).join("");
      this.querySelector("#rows").innerHTML = rows || "<tr><td colspan='5'>No snapshots yet.</td></tr>";
      this.querySelector("#snapshots").innerHTML = snapshots
        .map((item) => `<option value="${item.snapshot_id}">${item.entity_id} · ${item.snapshot_id.slice(0, 8)}</option>`)
        .join("");
    } catch (err) {
      this._print({ error: String(err) });
    }
  }
}

customElements.define("entity-o-mat-panel", EntityOMatPanel);
