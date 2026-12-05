# ADR-0006 — Summen-Propagation und automatische Pre-Snapshots

- **Status:** Accepted
- **Datum:** 2026-12-05

## Kontext

`statistics.sum` ist bei `state_class: total_increasing` eine monotone
Kumulierung. Wird in einem Zeitfenster ein Wert korrigiert, bleibt die Summe
aller **folgenden** Stundenzeilen sonst auf dem alten Pfad. Genau diese
Nachrechnung ist der Grund, warum Betreiber für Korrekturen direkt SQL öffnen.

Außerdem war jede Mutation (Restore, Splice, Sanitize) zwar über ein
zeilenbasiertes Receipt undo-fähig, aber es gab keinen automatischen
Sicherheits-Snapshot des Zustands **vor** dem Schreiben.

## Entscheidung

1. **Summen-Propagation:** Nach einem `apply_replace` wird die Differenz
   `neue letzte Summe - alte letzte Summe` im Fenster berechnet. Ist sie ungleich
   null, werden alle `statistics`- und `statistics_short_term`-Zeilen mit
   `start_ts > Fensterende` um dieses Delta verschoben. Das Receipt speichert
   `sum_shift` und `sum_shift_from_ts`; Undo verschiebt exakt zurück.
2. **Pre-Snapshot:** Vor jedem schreibenden Restore/Splice/Sanitize/
   Sandbox-Commit wird der aktuelle Zustand des Ziels als normaler Snapshot
   abgelegt. Die ID steht als `pre_snapshot_id` in der Antwort und im
   Journal-Eintrag.
3. **Undo-Historie:** `entity_o_mat.operations` liefert Receipts, Journal und
   Snapshots einer Entität, damit die Versionen sichtbar sind.

## Konsequenzen

- Korrekturen an einem monotonen Zähler bleiben in allen späteren
  Statistikzeilen konsistent.
- Ein fehlgeschlagener Undo ist unwahrscheinlicher, weil vorher ein
  vollständiger Snapshot existiert.
- Die Verschiebung setzt `has_sum=True` in der Statistik-Metadaten-Zeile voraus;
  für reine Mean-Serien bleibt sie aus.
- Externe Sinks (InfluxDB, Prometheus) und abgeleitete Sensoren werden dadurch
  nicht rückwirkend neu berechnet; `analyze` meldet aktive Sinks.
