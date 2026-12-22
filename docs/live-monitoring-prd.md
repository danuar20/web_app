# Live Monitoring Product Requirements

## Purpose and reference
Live Monitoring is a private ZTE UME realtime XLSX workspace. The visual reference is `E:\\MEAS\\Live_mon` (`dashboard.py`, `Live_KPI_Snapshot.html`, and `assets/claude_editorial_kit.css`). Existing NetKPI auth, shell, theme, and upload safety remain authoritative; the browser never invents KPI formulas, thresholds, POIs, or data.

## Users and core flow
Authenticated admin/viewer users can upload multiple XLSX exports, inspect dataset facts, filter the analytical board by POI/site, choose visible charts, and reopen their own durable snapshots. Guests cannot access the page or endpoints. Invalid files must produce a clear error without partial acceptance. Storage is atomic, user-isolated, bounded, and server paths never enter browser JSON.

## Page blueprint
1. Header: operations eyebrow, Live Monitoring title, and source context.
2. Ingestion: multi-file upload, saved snapshot reopen, optional allowlisted Drive import, and honest not-configured/error states.
3. Dataset facts: files, raw/unique rows, overlap replacements, sites/cells, time range, and granularity.
4. Live network pulse: POI filter, site filter, 2/3 charts-per-row selector, KPI toggles, text summary, and six independent trend panels.
5. Cell measurements: searchable latest-value table for audit and follow-up.

## Six KPI contract
| Chart | Key | Unit | Source column |
|---|---|---:|---|
| Payload | `pay` | MB | `4G Payload` |
| Max RRC User | `rrc` | users | `Max RRC Conn Users` |
| Active User | `act` | users | `New Active Users` |
| DL Thp | `dl_thp` | Mbps | `DL User throughput` |
| DL PRB | `dl_prb` | % | `DL PRB Utilization` |
| CPU Util | `cpu` | % | `Peak CPU Utilization Rate` |

Each series uses `ts_idx` to align sparse cell readings to server timestamps. Missing values remain gaps, not false zeros. Summary values are latest available values for visible rows and are not presented as a made-up time-series aggregate.

## POI and layout behavior
POI options come only from server `poi_catalog`/site mappings; site options come from the loaded dataset. Selecting a POI retains mapped active sites. Desktop supports two or three columns; at <=900px use two, at <=580px one. Chart viewport is 250px desktop and 230px small-screen, with responsive width and native-unit axes. Controls wrap, cards use 16px spacing and 20px analytical padding, and labels/status are keyboard-accessible.

## Safety and Drive
Only `.xlsx` is accepted; filenames, archive signatures/members, count, and byte limits are validated. No pickle or arbitrary execution. `LIVE_MONITORING_DRIVE_FOLDER` may expose only server-local allowlisted XLSX files; credentials, URLs, and client paths are never accepted. Selected files are copied atomically before parsing.

## Acceptance criteria
- Six named KPI chart toggles render from four actual reference files without JavaScript errors.
- POI/site filters update all charts, summary, and table from the same visible rows.
- Each chart preserves its own unit and sparse readings.
- Responsive 2/3-column and mobile sizing meet the specification.
- Actual counts and values are shown; no sample data is used.
- Auth, isolation, upload limits, Drive allowlist, navigation, and theme remain intact.
- Python tests, template JavaScript syntax, and a real saved/reference snapshot are exercised.
