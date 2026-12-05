# ADR-0005 — Restore-Konfliktstrategien

- **Status:** Accepted
- **Datum:** 2026-12-05
- **Ersetzt teilweise:** ADR-0002 (Konfliktverhalten)

## Kontext

ADR-0002 hat Restore bewusst auf `strict` beschränkt: ein belegtes Fenster wird
abgelehnt. Splicing bot bereits `gap_fill`, `overwrite` und `additive`. Nutzer
wollen dieselben Strategien auch beim Wiederherstellen eines Snapshots, ohne
den Umweg über einen separaten Splice-Aufruf.

## Entscheidung

`entity_o_mat.restore` erhält `strategy`:

- `strict` (Default): unverändertes Verhalten aus ADR-0002, belegte Fenster
  werden abgelehnt.
- `gap_fill`: fehlende Zeitstempel und `unavailable`/`unknown`-Werte werden
  ergänzt, vorhandene gültige Werte bleiben.
- `overwrite`: das Zielfenster wird durch die Snapshot-Werte ersetzt.
- `additive`: numerische States und Statistik-Mittelwerte werden addiert
  (gewichtete Mittel für Statistics).

Alle Strategien außer `strict` laufen über `apply_replace` mit Receipt. Vor dem
Schreiben wird automatisch ein Pre-Snapshot des Ziels abgelegt.

## Konsequenzen

- `strict` bleibt der sichere Default für „ich will genau diesen Zustand".
- `overwrite`/`gap_fill`/`additive` sind undo-fähig über das Receipt.
- Ein Restore in ein fremdes Ziel erzeugt dort eine neue Statistik-Metadaten-
  Zeile, auch wenn der Snapshot nur Short-term-Statistics enthält.
- `old_state_id` wird weiterhin nicht rekonstruiert (ADR-0002).
