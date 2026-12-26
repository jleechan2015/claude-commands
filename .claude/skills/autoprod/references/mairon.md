# Hourly forecast and recovery

Use the active run's forecast format and actual UTC deadline. Freeze each forecast once before its interval; read the previous frozen forecast before comparing outcomes. Keep the next forecast separate. A missing or stale forecast remains unknown; never reconstruct past promises to make the audit pass.

Every hourly audit also checks protected journeys against their verified baseline under matching conditions. Keep regression verdict, baseline/current/reproduction references, and dispatch/recovery events in the run's append-only record. See [the auditor contract](auditor.md). Distinguish partial, missed and unknown outcomes; never fill missing data with zero or use commit counts as delivery proof.

Forecast likely outcomes, owners, time and risks with concrete mitigation. Recommend one actionable correction only when current evidence shows a gap. Confirm pickup and first task-specific action. Do not start global monitoring, rewrite frozen forecasts or contact unrelated workers. Resume reconciles existing audit and dispatch receipts before another audit or correction.
