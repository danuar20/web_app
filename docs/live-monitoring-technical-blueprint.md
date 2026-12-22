# Live Monitoring Technical Blueprint

## Architecture
Blueprint `/live_monitoring` serves a GET page and a multipart POST. An isolated ingestion module reuses the reviewed reference ZTE parser and aggregation, but disables disk pickle loading/writing. The browser receives escaped JSON via Jinja `tojson`; charts use existing Chart.js dependency. No DB schema migration.

## Data flow
Authenticate and reject guests → validate count, names, compressed bytes and XLSX ZIP members/expanded bytes → stage in temporary directory → parse all staged files in submission order using deterministic mtimes → aggregate by `(cell, timestamp)` with newest upload winning → render site/cell/alert views → delete temporary files. Requests never share datasets or uploaded files.

## Interface and integration
Register blueprint in `app/routes/__init__.py` and `app/__init__.py`; insert sidebar link after WPC submenu within its existing non-guest conditional. Template extends `base.html`, follows dark/light CSS variables, offers multi-file upload and explicit loading/error states, real KPI and site charts, and cell-level drilldown.

## Security
No pickle, no file serving, no arbitrary path input, no external Drive API or credentials. Reject unsafe ZIP members, symlinks, oversized archives, unsupported schema and decompression bombs. Limit file count and individual/total sizes. Flask's CSRF conventions are checked before route implementation; the route never mutates persistent state. Configured Drive sync may be added later after operator review.

## Verification
Tests cover unauthenticated/guest denial, invalid archive, duplicate precedence and reference file dataset counts. Execute all available tests and Node JS syntax verification, then smoke-test the browser UI.
