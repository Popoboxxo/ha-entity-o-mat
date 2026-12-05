# ADR-0003 — Simulator: Testsuite zuerst, UI-Demo später

- **Status:** Accepted
- **Datum:** 2026-12-05
- **Kontext:** Offene Frage 4 aus `docs/architekturkonzept.md`.

## Kontext

Der Entity-Simulator kann zwei Rollen haben: dauerhafte HACS-Testsuite
(deterministische Referenzdaten, Ground Truth) oder sichtbares UI-Feature
(„Demo-Modus" im Panel).

## Entscheidung

Der Simulator startet als **Bibliothek und Testsuite**:

- `simulator.py` erzeugt Timelines ohne Home-Assistant-Abhängigkeit,
- `scenario.py` + `analysis.py` bilden den Ground-Truth-Vergleich ab,
- Beispielszenarien liegen in `docs/scenarios/` und sind per Test abgesichert.

Ein UI-Demo-Modus wird frühestens mit dem Custom Panel (Roadmap-Phase 5)
umgesetzt. Dann kann ein `entity_o_mat.simulate`-Service die Szenarien
exponieren, inklusive der Markierungsregeln `sim_*` und
`entity_o_mat_simulated: true`.

## Konsequenzen

- Kein UI-Aufwand in Phase 2; der Simulator liefert sofort den I4-Testinput.
- Die Szenario-YAML ist bereits jetzt stabil genug, um sie später im Panel
  wiederzuverwenden.
- Simulierte Entitäten werden erst mit Phase 2+ in den Recorder geschrieben;
  bis dahin bleiben sie reine In-Memory-Timelines.
