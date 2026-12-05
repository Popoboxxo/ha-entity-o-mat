# ADR-0002 — Restore-Semantik: Gap-Fill ohne `old_state_id`-Rekonstruktion

- **Status:** Accepted; Konfliktverhalten teilweise ersetzt durch ADR-0005
- **Datum:** 2026-12-05
- **Kontext:** Offene Frage 3 aus `docs/architekturkonzept.md`.

## Kontext

Die Recorder-Tabelle `states` verweist über `old_state_id` auf den vorherigen
State. Dieser Zeiger wird vom Recorder beim Schreiben gepflegt und von
History-/Logbook-Abfragen genutzt. Ein Restore kann theoretisch versuchen,
eine vollständige Kette über den eingefügten Zeitraum zu rekonstruieren.

Das ist riskant: `old_state_id` verweist über Zeitfenster und Entities hinweg;
eine nachträgliche Kette kann bestehende History-Abfragen verfälschen, wenn
zwischen Quelle und Ziel weitere States liegen.

## Entscheidung

Restore schreibt **Gap-Fill**: States und Statistics werden mit ihren
Original-Zeitstempeln eingefügt, `old_state_id` bleibt `NULL`. Es wird keine
Kette rekonstruiert. Das gilt für Phase 1 und für das geplante Splicing
(Phase 4), solange keine dedizierte Chain-Rekonstruktion mit eigenen Tests
existiert.

Konfliktverhalten: Ein Restore in ein Ziel, das im Zeitfenster bereits
Statistics besitzt, wird **abgelehnt** (`RestoreConflictError`). Die
Konfliktstrategien `overwrite` / `gap_fill` / `additive` aus dem Konzept sind
noch nicht implementiert; sie kommen mit expliziter Semantik und Tests.

## Konsequenzen

- Kein Risiko für bestehende `old_state_id`-Ketten.
- History-Abfragen, die eine lückenlose Kette erwarten, sehen am eingefügten
  Zeitraum einen Sprung; das ist dokumentiert und für Snapshots/Restores
  akzeptabel.
- Undo kann exakt über die im Receipt gespeicherten Row-IDs arbeiten.
- Ein späteres `overwrite`-Szenario braucht eine eigene Transaktion, die alte
  und neue Zeilen gemeinsam behandelt.
