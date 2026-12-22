---
name: logfire-dashboards
description: Create, edit, or debug Pydantic Logfire dashboards for this project, including variable substitution, panel queries, and the versioned snapshots in logfire/dashboards. Use for any Logfire dashboard or panel work.
---

# Logfire dashboards

Use the Logfire connector's `dashboard_*` tools with `project: "portfolio"`; the token
covers more than one project. Call `dashboard_panel_reference` for panel types, layout and
query formats, and `query_schema_reference` for the tables.

Dashboards are snapshotted in this repository. After changing one, follow
[the snapshot guide](../../../logfire/dashboards/README.md) so the two do not drift.

## Behavior the references do not explain

- **`$variable` is replaced by its value with the single quotes included.** Write
  `CASE WHEN $metric = 'Runs'`. Quoting it (`'$metric'`) produces `''Runs''`, which is
  invalid SQL.
- **Variable values cannot contain `$`, `(` or `)`.** The substitution step reads them as
  more variables, or fails to parse.
- **`$resolution` is built in** on dashboards with time series panels. Use it as
  `time_bucket($resolution, start_timestamp) AS x`; the time column must be named `x`.
- **A `CASE` that switches metrics needs one numeric type across its branches.** Use
  `COUNT(*) * 1.0` beside `ROUND(SUM(cost), 4)`.
- **Bar charts draw the first row at the bottom.** To put the largest on top, wrap the
  query: `SELECT * FROM (... ORDER BY value DESC) ORDER BY value ASC`.
- **Some span names contain an em-dash**, for example
  `trigger processed silently — no action needed`. Match the actual character.

## When a panel errors but the query works

The cause is usually substitution. Run the query through `query_run` with the values put
in by hand, or turn on "Show rendered query" in the panel editor. Error column numbers
refer to the rendered query, so they shift after each variable. `query_run` defaults to a
recent time window; pass explicit bounds before concluding there is no data.
