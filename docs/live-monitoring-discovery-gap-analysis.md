# Live Monitoring Discovery and Gap Analysis

## Evidence reviewed
- Reference `E:/MEAS/Live_mon/ingest.py`: supported ZTE schemas, ratio scaling, `(Cell Name, Collection Time)` last-file-wins deduplication, and alert thresholds.
- Reference `server.py`/`dashboard.py`: folder-oriented API and dashboard presentation.
- `sync_gdrive.py`: `gdown`-based folder replacement and reload callback; it requires an explicit folder ID and is not configured in this application.
- Target Flask factory, route registry, guest guard, and sidebar WPC block.
- Four XLSX exports under `E:/MEAS/Live_mon/10Dec2026_LiveMon`.

## Gaps and decisions
1. The target application has no native Live Monitoring blueprint or storage model. Implement request-scoped in-memory processing; no pickle cache is used.
2. Drive credentials/configuration are absent from reviewed application files. Do not invent a Drive endpoint; expose an optional configured local synced-folder setting only when explicitly configured.
3. Existing guest access is enforced globally, but the new blueprint is deliberately not guest-allowlisted; backend and menu both exclude guests.
4. Uploads are validated as XLSX ZIP archives, bounded by count/size/uncompressed size, and stored only in a temporary per-request workspace.
5. Reference KPI semantics are retained for the fields rendered: percentage ratios are multiplied by 100, files are ordered by mtime/name, and later records replace overlapping cell/time keys.
