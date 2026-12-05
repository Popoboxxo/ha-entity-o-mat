# E2E-Instanz (Home Assistant 2026.11)

Die Tests in `tests/` laufen HA-frei. Diese Instanz prüft zusätzlich den
Recorder-Pfad gegen eine echte Home-Assistant-2026.11-Installation:

- `entity_o_mat.snapshot` liest echte `states`/`statistics`-Zeilen,
- `entity_o_mat.restore` schreibt States + Statistics für eine Zielentität,
- ein Snapshot der Kopie ist diff-identisch zur Quelle (I4 auf DB-Ebene),
- `entity_o_mat.undo` entfernt exakt die geschriebenen Zeilen wieder,
- `entity_o_mat.clone` eine neue Registry-Identität anlegt (und Undo sie entfernt),
- `entity_o_mat.splice`/`sanitize` eine Timeline ersetzen und per Undo zurückrollen,
- `entity_o_mat.simulate` ein Szenario schreibt, der Scanner den Spike findet
  (`hit_rate=1.0`) und `stop` die Zeilen wieder entfernt,
- WebSocket (`list_snapshots`, `preview`, `timeline`) und das Panel-Asset erreichbar sind.

## Aufsetzen

```bash
scripts/e2e/setup_instance.sh          # Default: /home/hermes/ha-test
/home/hermes/ha-test/venv/bin/hass \
  --config /home/hermes/ha-test/config \
  --skip-pip --ignore-os-check \
  --log-file /home/hermes/ha-test/ha.log --log-no-color
```

Die Instanz nutzt `uv` (kein `ensurepip` für Python 3.14 nötig). Das Skript
überschreibt eine vorhandene `configuration.yaml` nicht.

## Laufen lassen

```bash
/home/hermes/ha-test/venv/bin/python scripts/e2e/run_e2e.py \
  --base-url http://127.0.0.1:8123 \
  --token-file /home/hermes/ha-test/token
```

Beim ersten Lauf legt der Runner per Onboarding den Benutzer `e2e` an, holt
einen Access-Token (Datei, `chmod 600`) und erzeugt den `entity_o_mat`-
Config-Entry über den WebSocket-Config-Flow.

Der Lauf dauert ~2 Minuten: Er erzeugt ~45 s Recorder-History und importiert
zwei Stundenstatistiken über den Test-Treiber `e2e_driver` (offizielle
`async_import_statistics`-API). Ohne Treiber würden Stundenstatistiken erst zur
Minute :55 des Stundenlaufs entstehen.

Der Treiber ist **keine** Integrationsfunktion, sondern liegt unter
`scripts/e2e/driver_component/` und wird von `setup_instance.sh` in die Instanz
kopiert. Er bietet zusätzlich `e2e_driver.clear_entity` für idempotente Läufe.

Ist der gespeicherte Access-Token abgelaufen, meldet sich der Runner mit den
E2E-Zugangsdaten (`e2e` / `entity-o-mat-e2e`) neu an und schreibt den Token
zurück.

## Zurücksetzen

```bash
pkill -f 'hass --config /home/hermes/ha-test/config' || true
rm -rf /home/hermes/ha-test/config/.storage \
       /home/hermes/ha-test/config/home-assistant_v2.db* \
       /home/hermes/ha-test/token
```

Danach startet die Instanz wieder im Onboarding-Zustand.
