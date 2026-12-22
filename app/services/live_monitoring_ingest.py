"""Cached ZTE Realtime Monitoring (.xlsx) multi-folder ingestion and normalization engine."""

from __future__ import annotations

import csv
import hashlib
import os
import re
import threading
import tempfile
import shutil
from pathlib import Path
from werkzeug.utils import secure_filename
import time
import warnings
import zipfile
from collections import defaultdict
from datetime import datetime
from typing import Any

import openpyxl
from psycopg2.extras import execute_values

try:  # Rust-backed reader: ~50x faster than openpyxl on ZTE UME exports
    import python_calamine as _calamine  # type: ignore
except Exception:  # pragma: no cover
    _calamine = None

warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")

BASE_DIR = r"D:\py\live_mon"
DEFAULT_FOLDER = os.path.join(BASE_DIR, "manokwari_mixue_meas")
ALL_FOLDERS_ID = "__ALL__"
_SKIP_DIRS = {"__pycache__", "snapshots", "assets", "templates", "scripts", ".kpi_cache"}  # plus any "_"/"." prefixed dir (backups)
_DISK_CACHE_VER = "v3"

THRESHOLDS: dict[str, dict[str, float]] = {
    "critical": {
        "cssr_lt": 95.0,
        "drop_gt": 2.0,
        "cpu_gte": 95.0,
        "dl_prb_gte": 80.0,
        "ul_prb_gte": 80.0,
        "ni_gt": -100.0,
    },
    "watch": {
        "cssr_lt": 98.5,
        "drop_gt": 0.8,
        "cpu_gte": 80.0,
        "dl_prb_gte": 60.0,
        "ul_prb_gte": 60.0,
        "ni_gt": -105.0,
    },
}

_SITE_CODE_RE = re.compile(r"([A-Z]{2,4}\d{3})")
_CELL_CODE_SECTOR_RE = re.compile(r"_([A-Z]{2})(\d+)$")

_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()
# Per-file parse cache: full_path -> (size, mtime_ns, parsed). A new drop only parses the new file.
_FILE_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
READER = "calamine" if _calamine is not None else "openpyxl"


def stage_dataset_rows(dataset: dict[str, Any], filenames: list[str]) -> list[tuple[Any, ...]]:
    """Flatten the normalized chart payload into one row per cell/timestamp."""
    timestamps = dataset.get("timestamps", [])
    rows = []
    metric_names = ("cssr", "drop", "dl_prb", "ul_prb", "pay", "act", "rrc", "cpu", "ni", "s1", "ifho", "csfb", "dl_thp", "ul_thp")
    for cell in dataset.get("cells", []):
        for pos, ts_idx in enumerate(cell.get("ts_idx", [])):
            values = [cell.get(name, [None] * (pos + 1))[pos] if pos < len(cell.get(name, [])) else None for name in metric_names]
            timestamp = timestamps[ts_idx] if 0 <= ts_idx < len(timestamps) else ""
            rows.append((cell.get("name", ""), cell.get("site_id", ""), timestamp, *values,
                         cell.get("cell_id", ""), cell.get("site_name", ""), cell.get("enb_id", ""),
                         cell.get("tech", ""), cell.get("code", ""), cell.get("sector", ""), list(filenames)))
    return rows


def stage_dataset_postgres(dataset: dict[str, Any], filenames: list[str], connection) -> dict[str, Any]:
    """Atomically replace livemon_temp and return the snapshot read back from PostgreSQL."""
    import json

    rows = stage_dataset_rows(dataset, filenames)
    columns = ("cell_name, site_id, collection_time, cssr, drop_rate, dl_prb, ul_prb, payload, active_users, "
               "rrc_users, cpu, ni, s1_sr, ifho_sr, csfb_sr, dl_throughput, ul_throughput, cell_id, site_name, "
               "enb_id, tech, cell_code, sector, source_files, dataset_json")
    snapshot = json.dumps(dataset, separators=(",", ":"))
    batch_rows = []
    for row in rows:
        batch_rows.append(row[:-1] + (json.dumps(row[-1]), None))
    if batch_rows:
        # Snapshot JSON is retained once per replacement, not copied for every sample.
        batch_rows[0] = batch_rows[0][:-1] + (snapshot,)
    cur = connection.cursor()
    try:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('livemon_temp_replace'))")
        cur.execute("""CREATE TABLE IF NOT EXISTS livemon_temp (
            cell_name text NOT NULL, site_id text NOT NULL, collection_time text NOT NULL,
            cssr double precision, drop_rate double precision, dl_prb double precision, ul_prb double precision,
            payload double precision, active_users double precision, rrc_users double precision, cpu double precision,
            ni double precision, s1_sr double precision, ifho_sr double precision, csfb_sr double precision,
            dl_throughput double precision, ul_throughput double precision, cell_id text, site_name text,
            enb_id text, tech text, cell_code text, sector text, source_files jsonb NOT NULL, dataset_json jsonb)""")
        cur.execute("TRUNCATE livemon_temp")
        if rows:
            execute_values(cur, "INSERT INTO livemon_temp (" + columns + ") VALUES %s",
                           batch_rows, page_size=1000)
        cur.execute("SELECT cell_name, site_id, collection_time, cssr, drop_rate, dl_prb, ul_prb, payload, active_users, rrc_users, cpu, ni, s1_sr, ifho_sr, csfb_sr, dl_throughput, ul_throughput FROM livemon_temp ORDER BY collection_time, cell_name")
        saved_rows = cur.fetchall()
        result = json.loads(snapshot)
        metric_names = ("cssr", "drop", "dl_prb", "ul_prb", "pay", "act", "rrc", "cpu", "ni", "s1", "ifho", "csfb", "dl_thp", "ul_thp")
        by_key = {(row[0], row[2]): row[3:] for row in saved_rows}
        timestamps = result.get("timestamps", [])
        for cell in result.get("cells", []):
            for metric in metric_names:
                cell[metric] = []
            for ts_idx in cell.get("ts_idx", []):
                values = by_key[(cell.get("name", ""), timestamps[ts_idx])]
                for metric, value in zip(metric_names, values):
                    cell[metric].append(value)
        connection.commit()
        return result
    except Exception:
        connection.rollback()
        raise
    finally:
        cur.close()


def _pretty_folder_label(name: str) -> str:
    cleaned = re.sub(r"_meas$", "", name, flags=re.IGNORECASE)
    parts = [p for p in cleaned.split("_") if p]
    return " ".join(p.capitalize() for p in parts) if parts else name


def _list_xlsx_entries(folder: str, folder_id: str | None = None) -> list[tuple[str, str, str, int, int]]:
    """Return sorted (folder_id, name, full_path, size, mtime_ns) excluding Excel lock files."""
    if not os.path.isdir(folder):
        return []
    fid = folder_id or os.path.basename(os.path.normpath(folder))
    entries: list[tuple[str, str, str, int, int]] = []
    for name in os.listdir(folder):
        if name.startswith("~$") or not name.lower().endswith(".xlsx"):
            continue
        full_path = os.path.join(folder, name)
        if not os.path.isfile(full_path):
            continue
        try:
            st = os.stat(full_path)
            entries.append((fid, name, full_path, st.st_size, st.st_mtime_ns))
        except OSError:
            continue
    entries.sort(key=lambda item: (item[4], item[1]))
    return entries


def list_meas_folders(base_dir: str = BASE_DIR) -> list[dict[str, Any]]:
    """Discover immediate measurement subfolders under base_dir."""
    if not os.path.isdir(base_dir):
        return []
    folders: list[dict[str, Any]] = []
    for name in sorted(os.listdir(base_dir)):
        if name.startswith((".", "_")) or name.lower() in _SKIP_DIRS:
            continue
        full_path = os.path.join(base_dir, name)
        if not os.path.isdir(full_path):
            continue
        entries = _list_xlsx_entries(full_path, name)
        h = hashlib.sha1()
        for _, fn, _, sz, mt in entries:
            h.update(f"{name}/{fn}|{sz}|{mt};".encode("utf-8"))
        folders.append(
            {
                "id": name,
                "label": _pretty_folder_label(name),
                "path": full_path,
                "file_count": len(entries),
                "fingerprint": h.hexdigest()[:16],
            }
        )
    return folders


def resolve_folder_paths(base_dir: str = BASE_DIR, folder_id: str | None = None) -> tuple[str, str, list[tuple[str, str]]]:
    """Resolve folder_id into (resolved_id, label, [(fid, path), ...])."""
    discovered = list_meas_folders(base_dir)
    if folder_id == ALL_FOLDERS_ID:
        return (
            ALL_FOLDERS_ID,
            "All Folders",
            [(f["id"], f["path"]) for f in discovered],
        )

    if folder_id:
        for f in discovered:
            if f["id"] == folder_id:
                return (f["id"], f["label"], [(f["id"], f["path"])])
        if os.path.isdir(folder_id):
            fid = os.path.basename(os.path.normpath(folder_id))
            return (fid, _pretty_folder_label(fid), [(fid, folder_id)])

    # Default: first subfolder with xlsx files, else first subfolder, else DEFAULT_FOLDER
    for f in discovered:
        if f["file_count"] > 0:
            return (f["id"], f["label"], [(f["id"], f["path"])])
    if discovered:
        f0 = discovered[0]
        return (f0["id"], f0["label"], [(f0["id"], f0["path"])])
    fid = os.path.basename(os.path.normpath(DEFAULT_FOLDER))
    return (fid, _pretty_folder_label(fid), [(fid, DEFAULT_FOLDER)])


def folder_fingerprint(
    folder: str | None = None,
    base_dir: str = BASE_DIR,
    folder_id: str | None = None,
) -> str:
    """Deterministic SHA-1 fingerprint over sorted (folder_id/filename, size, mtime_ns)."""
    if folder_id is not None or folder is None:
        _, _, pairs = resolve_folder_paths(base_dir, folder_id)
    else:
        fid = os.path.basename(os.path.normpath(folder))
        pairs = [(fid, folder)]

    all_entries: list[tuple[str, str, str, int, int]] = []
    for fid, p in pairs:
        all_entries.extend(_list_xlsx_entries(p, fid))
    all_entries.sort(key=lambda item: (item[0], item[4], item[1]))

    h = hashlib.sha1()
    for fid, name, _, size, mtime_ns in all_entries:
        h.update(f"{fid}/{name}|{size}|{mtime_ns};".encode("utf-8"))
    return h.hexdigest()[:16]


def _open_workbook_with_retry(path: str):
    """Open openpyxl workbook with 3x retry for mid-copy files."""
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            return openpyxl.load_workbook(path, read_only=True, data_only=True)
        except (PermissionError, OSError, zipfile.BadZipFile) as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(0.25)
    raise last_err if last_err else OSError(f"Failed to open {path}")


def _read_rows(path: str) -> list[list[Any]]:
    """Read first sheet as a list of rows. calamine fast path, openpyxl fallback, 3x retry for mid-copy files."""
    last_err: Exception | None = None
    if _calamine is not None:
        for attempt in range(3):
            try:
                wb = _calamine.CalamineWorkbook.from_path(path)
                return [list(r) for r in wb.get_sheet_by_index(0).to_python()]
            except Exception as exc:  # locked / truncated while UME is still writing
                last_err = exc
                if attempt < 2:
                    time.sleep(0.25)
    try:
        wb = _open_workbook_with_retry(path)
    except Exception as exc:
        raise last_err or exc
    try:
        return [list(r) for r in wb[wb.sheetnames[0]].iter_rows(values_only=True)]
    finally:
        wb.close()


def _detect_tech(headers: list[str], filename: str) -> str:
    joined = " | ".join(headers)
    fn_upper = filename.upper()
    if "E-UTRAN FDD Cell Name" in joined or ("ITBBU" in fn_upper and "FDD" in fn_upper):
        return "ITBBU-FDD"
    if "E-UTRAN TDD Cell Name" in joined or "ITBBU" in fn_upper or "eNodeB CU Name" in joined:
        return "ITBBU-TDD"
    if "TDD_v5" in joined or "SDR-TDD" in fn_upper or "SDR_TDD" in fn_upper or "TDD" in fn_upper:
        return "SDR-TDD"
    return "SDR-FDD"


def _find_col(headers: list[str], *substrings: str) -> int | None:
    lowered = [str(h or "").strip().lower() for h in headers]
    for sub in substrings:
        s = sub.lower()
        for idx, col in enumerate(lowered):
            if col == s:
                return idx
    for sub in substrings:
        s = sub.lower()
        for idx, col in enumerate(lowered):
            if s in col:
                return idx
    return None


def _to_float(val: Any) -> float | None:
    if val is None or val == "" or val == "-":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        s = str(val).strip()
        if s.endswith("%"):
            return float(s[:-1]) / 100.0
        return float(s)
    except (ValueError, TypeError):
        return None


def _to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _extract_site_id(me: str, enb_name: str, cell_name: str) -> str:
    for src in (me, enb_name, cell_name):
        m = _SITE_CODE_RE.search(src or "")
        if m:
            return m.group(1)
    return enb_name or me or "UNKNOWN"


def _extract_site_name(site_id: str, me: str, enb_name: str) -> str:
    cleaned = re.sub(r"\([^)]*\)$", "", me or enb_name or "").strip()
    parts = [p for p in cleaned.split("_") if p]
    loc = parts[-1] if parts else site_id
    if loc == site_id or not loc:
        return site_id
    return f"{site_id} · {loc}"


def _extract_code_sector(cell_name: str) -> tuple[str, str]:
    m = _CELL_CODE_SECTOR_RE.search(cell_name or "")
    if m:
        code = m.group(1)
        digits = m.group(2)
        if len(digits) == 2 and digits.startswith("0"):
            sec = f"S{int(digits)}"
        elif len(digits) >= 2:
            sec = f"S{digits[0]}"
        else:
            sec = f"S{digits}"
        return code, sec
    return "--", "--"


def _round_opt(val: float | None, ndigits: int = 2) -> float | None:
    if val is None:
        return None
    return round(val, ndigits)


def _sec_diff(t_newer: str, t_older: str) -> int:
    try:
        dt_n = datetime.strptime(t_newer, "%Y-%m-%d %H:%M:%S")
        dt_o = datetime.strptime(t_older, "%Y-%m-%d %H:%M:%S")
        return max(0, int((dt_n - dt_o).total_seconds()))
    except Exception:
        return 0


def load_poi_map(poi_file: str | None) -> dict[str, dict[str, Any]]:
    """Load optional Site ID -> POI mapping from an .xlsx (preferring 'Mapping_Detail' or 'poi') or .csv file.

    Supports cell-level or site-level tables (e.g. sheet 'poi' column 'live_mon_poi')
    and sites belonging to multiple POIs.
    """
    if not poi_file or not os.path.isfile(poi_file):
        return {}

    def _pick_sheet(names: list[str]) -> str:
        for exact in ("mapping_detail", "poi"):
            for sn in names:
                if sn.strip().lower() == exact:
                    return sn
        for sn in names:
            low = sn.strip().lower()
            if "mapping" in low or "poi" in low:
                return sn
        return names[0]

    rows: list[list[Any]] = []
    ext = os.path.splitext(poi_file)[1].lower()
    if ext == ".csv":
        with open(poi_file, encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                if any(str(c).strip() for c in row):
                    rows.append(list(row))
    elif _calamine is not None:
        wb = _calamine.CalamineWorkbook.from_path(poi_file)
        sheet_name = _pick_sheet(list(wb.sheet_names))
        for r in wb.get_sheet_by_name(sheet_name).to_python():
            if any(c is not None and str(c).strip() for c in r):
                rows.append(list(r))
    else:
        wb = _open_workbook_with_retry(poi_file)
        try:
            sheet_name = _pick_sheet(list(wb.sheetnames))
            ws = wb[sheet_name]
            for r in ws.iter_rows(values_only=True):
                if any(c is not None and str(c).strip() for c in r):
                    rows.append(list(r))
        finally:
            wb.close()

    if len(rows) < 2:
        return {}

    headers = [_to_str(h) for h in rows[0]]
    idx_site = _find_col(headers, "Site ID", "SiteID", "site_id", "NE", "eNodeB", "Site")
    idx_poi = _find_col(headers, "live_mon_poi", "live_mon", "Lokasi / POI", "POI Name", "POI", "Lokasi", "Event", "Venue", "Location", "Remark")
    if idx_site is None:
        idx_site = 0
    if idx_poi is None:
        idx_poi = 1 if len(headers) > 1 else 0

    poi_map: dict[str, dict[str, Any]] = {}
    for row in rows[1:]:
        raw_site = _to_str(row[idx_site] if idx_site < len(row) else "")
        if not raw_site:
            continue
        m = _SITE_CODE_RE.search(raw_site.upper())
        sid = m.group(1) if m else raw_site.upper()
        poi_val = _to_str(row[idx_poi] if idx_poi < len(row) else "")
        meta = {}
        for i, h in enumerate(headers):
            if i in (idx_site, idx_poi) or not h:
                continue
            v = _to_str(row[i] if i < len(row) else "")
            if v:
                meta[h] = v

        existing = poi_map.get(sid)
        if existing is None:
            pois_list = [poi_val] if poi_val else []
            poi_map[sid] = {"poi": " · ".join(pois_list), "pois": pois_list, "meta": meta}
        else:
            if poi_val and poi_val not in existing["pois"]:
                existing["pois"].append(poi_val)
                existing["poi"] = " · ".join(existing["pois"])
            for k, v in meta.items():
                if k not in existing["meta"]:
                    existing["meta"][k] = v
    return poi_map


def load_dataset(
    folder: str | None = None,
    force: bool = False,
    base_dir: str = BASE_DIR,
    folder_id: str | None = None,
    poi_file: str | None = None,
    poi_name: str | None = None,
) -> dict[str, Any]:
    """Load, normalize, deduplicate, and cache all ZTE realtime .xlsx files in one or all folders."""
    with _CACHE_LOCK:
        if folder_id is not None or folder is None:
            resolved_id, folder_label, pairs = resolve_folder_paths(base_dir, folder_id)
        else:
            resolved_id = os.path.basename(os.path.normpath(folder))
            folder_label = _pretty_folder_label(resolved_id)
            pairs = [(resolved_id, folder)]

        fp = folder_fingerprint(base_dir=base_dir, folder_id=resolved_id) if (folder_id is not None or folder is None) else folder_fingerprint(folder=folder)
        poi_sig = ""
        if poi_file and os.path.isfile(poi_file):
            st = os.stat(poi_file)
            poi_sig = f"|{poi_file}:{st.st_size}:{st.st_mtime_ns}"
        cache_key = f"{base_dir}::{resolved_id}::{poi_file or ''}::{poi_name or ''}"
        full_fp = f"{_DISK_CACHE_VER}|{fp}{poi_sig}"
        if not force and cache_key in _CACHE and _CACHE[cache_key][0] == full_fp:
            return _CACHE[cache_key][1]

        # Request data is cached in memory only. Never deserialize disk content.
        poi_map = load_poi_map(poi_file)
        payload = _build_dataset(
            resolved_id,
            folder_label,
            pairs,
            fp,
            poi_file=poi_file,
            poi_map=poi_map,
            poi_name=poi_name,
        )
        _CACHE[cache_key] = (full_fp, payload)
        return payload


def _parse_file_cached(fid: str, name: str, full_path: str, size_bytes: int, mtime_ns: int) -> dict[str, Any]:
    """Parse one export, memoised on (size, mtime_ns) so unchanged files are never re-read."""
    hit = _FILE_CACHE.get(full_path)
    if hit and hit[0] == size_bytes and hit[1] == mtime_ns and hit[2]["audit"]["folder_id"] == fid:
        return hit[2]
    parsed = _parse_file(fid, name, full_path, size_bytes, mtime_ns)
    if parsed["audit"]["status"] == "ok":  # never cache a half-copied / locked read
        _FILE_CACHE[full_path] = (size_bytes, mtime_ns, parsed)
    return parsed


def _parse_file(fid: str, name: str, full_path: str, size_bytes: int, mtime_ns: int) -> dict[str, Any]:
    mtime_str = datetime.fromtimestamp(mtime_ns / 1e9).strftime("%Y-%m-%d %H:%M:%S")
    audit = {
        "folder_id": fid,
        "name": name,
        "tech": "UNKNOWN",
        "rows": 0,
        "t_min": "",
        "t_max": "",
        "mtime": mtime_str,
        "size_kb": round(size_bytes / 1024, 1),
        "status": "ok",
    }
    out: dict[str, Any] = {"audit": audit, "rows": [], "cell_meta": {}, "granularities": set()}
    try:
        all_rows = _read_rows(full_path)
    except Exception as exc:
        audit["status"] = f"read_error: {type(exc).__name__}"
        return out
    if not all_rows or not any(c not in (None, "") for c in all_rows[0]):
        audit["tech"] = "EMPTY"
        audit["status"] = "empty"
        return out

    headers = [_to_str(h) for h in all_rows[0]]
    tech = _detect_tech(headers, name)
    audit["tech"] = tech

    idx_time = _find_col(headers, "Collection Time")
    idx_cell_name = _find_col(headers, "Cell Name", "E-UTRAN FDD Cell Name", "E-UTRAN TDD Cell Name")
    if idx_time is None or idx_cell_name is None:
        audit["status"] = "schema_error: missing Collection Time / Cell Name"
        return out
    idx_gran = _find_col(headers, "Granularity")
    idx_me = _find_col(headers, "Managed Element")
    idx_enb_id = _find_col(headers, "eNodeB ID", "eNodeBId", "eNodeB CU ID")
    idx_enb_name = _find_col(headers, "eNodeB Name", "eNodeB CU Name")
    idx_cell_id = _find_col(headers, "Cell ID", "E-UTRAN FDD Cell ID", "E-UTRAN TDD Cell ID", "cellId")
    pct_cols = {
        "cssr": _find_col(headers, "CSSR"),
        "drop": _find_col(headers, "Service Drop Rate"),
        "dl_prb": _find_col(headers, "DL PRB Utilization"),
        "ul_prb": _find_col(headers, "UL PRB Utilization"),
        "cpu": _find_col(headers, "Peak CPU Utilization Rate"),
        "s1": _find_col(headers, "S1 Signaling SR"),
        "ifho": _find_col(headers, "IFHO SR"),
        "csfb": _find_col(headers, "CSFB SR"),
    }
    num_cols = {
        "pay": _find_col(headers, "4G Payload"),
        "act": _find_col(headers, "New Active Users"),
        "rrc": _find_col(headers, "Max RRC Conn Users"),
        "ni": _find_col(headers, "Average NI of Carrier"),
        "dl_thp": _find_col(headers, "DL User throughput"),
        "ul_thp": _find_col(headers, "UL User throughput"),
    }
    has_ni = num_cols["ni"] is not None

    def cell(row: list[Any], idx: int | None) -> Any:
        return row[idx] if idx is not None and idx < len(row) else None

    t_min = t_max = ""
    seen_meta: set[str] = set()
    for row in all_rows[1:]:
        t_val = _to_str(cell(row, idx_time))
        c_name = _to_str(cell(row, idx_cell_name))
        if not t_val or not c_name:
            continue
        audit["rows"] += 1
        if not t_min or t_val < t_min:
            t_min = t_val
        if t_val > t_max:
            t_max = t_val
        g = _to_str(cell(row, idx_gran))
        if g:
            out["granularities"].add(g)

        rec: dict[str, Any] = {}
        for k, idx in pct_cols.items():
            v = _to_float(cell(row, idx))
            rec[k] = v * 100.0 if v is not None else None
        for k, idx in num_cols.items():
            rec[k] = _to_float(cell(row, idx))
        out["rows"].append((c_name, t_val, rec))

        if c_name not in seen_meta:  # identity columns are constant per cell within one export
            seen_meta.add(c_name)
            me = _to_str(cell(row, idx_me))
            enb_name = _to_str(cell(row, idx_enb_name))
            site_id = _extract_site_id(me, enb_name, c_name)
            code, sector = _extract_code_sector(c_name)
            out["cell_meta"][c_name] = {
                "name": c_name,
                "cell_id": _to_str(cell(row, idx_cell_id)),
                "site_id": site_id,
                "site_name": _extract_site_name(site_id, me, enb_name),
                "me": me,
                "enb_id": _to_str(cell(row, idx_enb_id)),
                "tech": tech,
                "code": code,
                "sector": sector,
                "has_ni": has_ni,
                "folder_id": fid,
            }
    audit["t_min"], audit["t_max"] = t_min, t_max
    return out


def _build_dataset(
    resolved_id: str,
    folder_label: str,
    pairs: list[tuple[str, str]],
    fp: str,
    poi_file: str | None = None,
    poi_map: dict[str, dict[str, Any]] | None = None,
    poi_name: str | None = None,
) -> dict[str, Any]:
    poi_map = poi_map or {}
    entries: list[tuple[str, str, str, int, int]] = []
    for fid, p in pairs:
        entries.extend(_list_xlsx_entries(p, fid))
    entries.sort(key=lambda item: (item[4], item[1]))

    records: dict[tuple[str, str], dict[str, Any]] = {}
    cell_meta: dict[str, dict[str, Any]] = {}
    file_audit: list[dict[str, Any]] = []
    raw_rows = 0
    overlap_rows = 0
    granularities: set[str] = set()

    for fid, name, full_path, size_bytes, mtime_ns in entries:
        parsed = _parse_file_cached(fid, name, full_path, size_bytes, mtime_ns)
        file_audit.append(parsed["audit"])
        raw_rows += parsed["audit"]["rows"]
        granularities.update(parsed["granularities"])
        for c_name, t_val, rec in parsed["rows"]:
            key = (c_name, t_val)
            if key in records:
                overlap_rows += 1
            records[key] = rec
        cell_meta.update(parsed["cell_meta"])

    timestamps = sorted({t for _, t in records.keys()})
    ts_to_idx = {t: i for i, t in enumerate(timestamps)}
    global_t_max = timestamps[-1] if timestamps else ""

    by_cell: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for (c_name, t_val), rec in records.items():
        by_cell[c_name].append((ts_to_idx[t_val], rec))

    cells_out: list[dict[str, Any]] = []
    sites_map: dict[str, dict[str, Any]] = {}

    for c_name in sorted(cell_meta.keys()):
        meta = cell_meta[c_name]
        rows = sorted(by_cell[c_name], key=lambda item: item[0])
        c_t_min = timestamps[rows[0][0]] if rows else ""
        c_t_max = timestamps[rows[-1][0]] if rows else ""
        p_info = poi_map.get(meta["site_id"], {})
        c_pois = list(p_info.get("pois") or [])
        if not c_pois and poi_name:
            c_pois = [poi_name]

        cells_out.append(
            {
                "name": meta["name"],
                "cell_id": meta["cell_id"],
                "site_id": meta["site_id"],
                "site_name": meta["site_name"],
                "poi": " · ".join(c_pois),
                "pois": c_pois,
                "poi_meta": p_info.get("meta", {}),
                "enb_id": meta["enb_id"],
                "tech": meta["tech"],
                "code": meta["code"],
                "sector": meta["sector"],
                "has_ni": meta["has_ni"],
                "folder_id": meta["folder_id"],
                "t_min": c_t_min,
                "t_max": c_t_max,
                "ts_idx": [idx for idx, _ in rows],
                "cssr": [_round_opt(r["cssr"], 2) for _, r in rows],
                "drop": [_round_opt(r["drop"], 2) for _, r in rows],
                "dl_prb": [_round_opt(r["dl_prb"], 2) for _, r in rows],
                "ul_prb": [_round_opt(r["ul_prb"], 2) for _, r in rows],
                "pay": [_round_opt(r["pay"], 4) for _, r in rows],
                "act": [_round_opt(r["act"], 2) for _, r in rows],
                "rrc": [_round_opt(r["rrc"], 0) for _, r in rows],
                "cpu": [_round_opt(r["cpu"], 2) for _, r in rows],
                "ni": [_round_opt(r["ni"], 2) for _, r in rows],
                "s1": [_round_opt(r["s1"], 2) for _, r in rows],
                "ifho": [_round_opt(r["ifho"], 2) for _, r in rows],
                "csfb": [_round_opt(r["csfb"], 2) for _, r in rows],
                "dl_thp": [_round_opt(r["dl_thp"], 4) for _, r in rows],
                "ul_thp": [_round_opt(r["ul_thp"], 4) for _, r in rows],
            }
        )

        sid = meta["site_id"]
        if sid not in sites_map:
            sites_map[sid] = {
                "id": sid,
                "name": meta["site_name"],
                "me": meta["me"],
                "techs": set(),
                "cell_count": 0,
                "t_min": c_t_min,
                "t_max": c_t_max,
            }
        else:
            if c_t_min and (not sites_map[sid]["t_min"] or c_t_min < sites_map[sid]["t_min"]):
                sites_map[sid]["t_min"] = c_t_min
            if c_t_max and (not sites_map[sid]["t_max"] or c_t_max > sites_map[sid]["t_max"]):
                sites_map[sid]["t_max"] = c_t_max
        sites_map[sid]["techs"].add(meta["tech"])
        sites_map[sid]["cell_count"] += 1

    sites_out = []
    for s in sorted(sites_map.values(), key=lambda x: x["id"]):
        p_info = poi_map.get(s["id"], {})
        s_pois = list(p_info.get("pois") or [])
        if not s_pois and poi_name:
            s_pois = [poi_name]
        sites_out.append(
            {
                "id": s["id"],
                "name": s["name"],
                "me": s["me"],
                "poi": " · ".join(s_pois),
                "pois": s_pois,
                "poi_meta": p_info.get("meta", {}),
                "techs": sorted(s["techs"]),
                "cell_count": s["cell_count"],
                "t_min": s["t_min"],
                "t_max": s["t_max"],
                "stale_lag_sec": _sec_diff(global_t_max, s["t_max"]) if (global_t_max and s["t_max"]) else 0,
            }
        )

    active_site_ids = {s["id"] for s in sites_out}
    pois = sorted({p for s in sites_out for p in s["pois"] if p})

    poi_expected: dict[str, dict[str, Any]] = {}
    for sid, p_info in poi_map.items():
        cluster = p_info.get("meta", {}).get("Prefix / Cluster") or p_info.get("meta", {}).get("Cluster") or (sid[:3] if len(sid) >= 3 else "")
        for p_name in p_info.get("pois", []):
            entry = poi_expected.setdefault(p_name, {"poi": p_name, "cluster": cluster, "expected": []})
            if sid not in entry["expected"]:
                entry["expected"].append(sid)
            if not entry["cluster"] and cluster:
                entry["cluster"] = cluster

    poi_catalog = []
    for p_name, entry in poi_expected.items():
        exp = sorted(entry["expected"])
        act = [sid for sid in exp if sid in active_site_ids]
        miss = [sid for sid in exp if sid not in active_site_ids]
        poi_catalog.append(
            {
                "poi": p_name,
                "cluster": entry["cluster"],
                "expected_sites": exp,
                "active_sites": act,
                "missing_sites": miss,
            }
        )
    poi_catalog.sort(key=lambda x: (0 if x["active_sites"] else 1, -len(x["active_sites"]), x["poi"]))

    folder_display = ", ".join(p for _, p in pairs) if len(pairs) <= 1 else f"{len(pairs)} folders under {os.path.dirname(pairs[0][1])}"

    return {
        "meta": {
            "folder_id": resolved_id,
            "folder_label": folder_label,
            "folder": folder_display,
            "poi_file": poi_file or "",
            "poi_name": poi_name or "",
            "pois": pois,
            "poi_catalog": poi_catalog,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "fingerprint": fp,
            "files": file_audit,
            "raw_rows": raw_rows,
            "unique_rows": len(records),
            "overlap_rows": overlap_rows,
            "t_min": timestamps[0] if timestamps else "",
            "t_max": global_t_max,
            "granularity": ", ".join(sorted(granularities)) or "—",
            "site_count": len(sites_out),
            "cell_count": len(cells_out),
            "thresholds": THRESHOLDS,
            "reader": READER,
        },
        "timestamps": timestamps,
        "sites": sites_out,
        "cells": cells_out,
    }
