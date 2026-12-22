from functools import wraps
from pathlib import Path
import io
import os
import tempfile
import zipfile

from flask import Blueprint, current_app, render_template, request, send_file, session, jsonify, abort
import uuid
from app.services import live_monitoring_progress as progress_store
from openpyxl import Workbook

from werkzeug.utils import secure_filename

from app.routes._utils import login_required
from app.services.live_monitoring_ingest import load_dataset, load_poi_map, stage_dataset_postgres
from app.services.live_monitoring_drive import download_drive_files, LiveMonitoringDriveError
from app.db.db_webapp import get_postgres_connection

live_monitoring = Blueprint("live_monitoring", __name__)
MAX_FILES = 20
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_UNCOMPRESSED = 300 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 300


def _admin_only(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if session.get("role") != "admin":
            return "Access denied", 403
        return fn(*args, **kwargs)
    return wrapped


def _validate_xlsx(name, data):
    if not name.lower().endswith(".xlsx") or len(data) > MAX_FILE_BYTES:
        raise ValueError(f"{name}: expected .xlsx smaller than 25 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            names = archive.namelist()
            if not infos or len(infos) > 5000 or "[Content_Types].xml" not in names:
                raise ValueError("invalid XLSX archive")
            expanded = 0
            for info in infos:
                p = Path(info.filename)
                if p.is_absolute() or ".." in p.parts or info.flag_bits & 1:
                    raise ValueError("unsafe XLSX archive member")
                expanded += info.file_size
                if expanded > MAX_UNCOMPRESSED:
                    raise ValueError("XLSX expands beyond allowed limit")
                if info.file_size > 0 and info.compress_size == 0:
                    raise ValueError("invalid compressed member")
                if info.compress_size and info.file_size / info.compress_size > 200:
                    raise ValueError("XLSX compression ratio exceeds limit")
            if not any(n.startswith("xl/worksheets/") for n in names):
                raise ValueError("XLSX contains no worksheets")
    except zipfile.BadZipFile as exc:
        raise ValueError("file is not a valid XLSX archive") from exc


@live_monitoring.route("/live_monitoring/poi-sample", methods=["GET"])
@login_required
@_admin_only
def poi_sample():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "poi"
    sheet.append(["Site ID", "POI"])
    sheet.append(["COK244", "[replace with POI name]"])
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 18
    sheet.column_dimensions["B"].width = 32
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name="Live_Monitoring_POI_Template.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@live_monitoring.route("/live_monitoring/progress/<token>", methods=["GET"])
@login_required
@_admin_only
def live_monitoring_progress(token):
    if not progress_store.valid_token(token):
        abort(404)
    record = progress_store.read(token)
    if not record or record.get("owner") != _progress_owner():
        abort(404)
    return jsonify({key: record[key] for key in ("stage", "completed", "total", "elapsed_seconds", "status")})


def _progress_owner():
    if not session.get("live_progress_owner"):
        session["live_progress_owner"] = uuid.uuid4().hex
    return f"{session.get('username', '')}:{session['live_progress_owner']}"


@live_monitoring.route("/live_monitoring", methods=["GET", "POST"])
@login_required
@_admin_only
def live_monitoring_page():
    progress_token = request.headers.get("X-Live-Progress", "")
    if not progress_store.valid_token(progress_token):
        progress_token = ""
    owner = _progress_owner() if progress_token else None
    progress_total = len([f for f in request.files.getlist("files") if f and f.filename])
    if request.form.get("source") == "google_drive":
        progress_total = min(MAX_FILES, max(1, len(request.form.get("drive_urls", "").splitlines())))
    if progress_token:
        progress_store.create(progress_token, owner, progress_total)
    def progress(stage, completed=0, status="running"):
        if progress_token:
            progress_store.update(progress_token, owner, stage, completed, progress_total, status)

    result = None
    error = None
    filenames = []
    poi_path = None
    if request.method == "POST":
        source = request.form.get("source", "upload")
        files = [f for f in request.files.getlist("files") if f and f.filename]
        poi_upload = request.files.get("poi_file")
        poi_data = poi_upload.read(MAX_FILE_BYTES + 1) if poi_upload and poi_upload.filename else b""
        try:
            if not poi_data:
                raise ValueError("Upload a POI mapping XLSX before processing")
            poi_name = Path(poi_upload.filename.replace("\\", "/")).name
            _validate_xlsx(poi_name, poi_data)
            with tempfile.NamedTemporaryFile(suffix=".xlsx", prefix="live-poi-", delete=False) as poi_tmp:
                poi_tmp.write(poi_data)
                poi_path = poi_tmp.name
            try:
                poi_map = load_poi_map(poi_path)
            except Exception as exc:
                raise ValueError("Could not read the POI mapping. Use the sample template columns Site ID and POI.") from exc
            if not poi_map:
                raise ValueError("POI mapping has no valid Site ID and POI rows")
            progress("Validating input")
            if source == "google_drive":
                progress("Downloading Drive files")
                def drive_progress(completed, total):
                    nonlocal progress_total
                    progress_total = total
                    progress("Downloading Drive files", completed)
                loaded = download_drive_files(request.form.get("drive_urls", ""), progress=drive_progress)
                if not loaded or len(loaded) > MAX_FILES:
                    raise ValueError("Provide 1–20 Google Drive XLSX links")
                for safe, data in loaded:
                    _validate_xlsx(safe, data)
            elif source == "upload":
                if not files or len(files) > MAX_FILES:
                    raise ValueError("Select 1–20 XLSX files")
                loaded = []
                total = 0
                for file in files:
                    safe = Path(file.filename.replace("\\", "/")).name
                    data = file.read(MAX_FILE_BYTES + 1)
                    total += len(data)
                    if total > MAX_TOTAL_BYTES:
                        raise ValueError("Combined upload size exceeds 100 MB")
                    _validate_xlsx(safe, data)
                    loaded.append((safe, data))
            else:
                raise ValueError("Unknown data source")
            if sum(len(data) for _, data in loaded) > MAX_TOTAL_BYTES:
                raise ValueError("Combined upload size exceeds 100 MB")
            
            progress_total = len(loaded)
            progress("Preparing files")
            with tempfile.TemporaryDirectory(prefix="live-kpi-") as tmp:
                used = set()
                for i, (name, data) in enumerate(loaded):
                    safe = secure_filename(name) or f"export_{i}.xlsx"
                    stem, ext = os.path.splitext(safe)
                    candidate = safe
                    suffix = 1
                    while candidate.lower() in used:
                        candidate = f"{stem}_{suffix}{ext}"
                        suffix += 1
                    used.add(candidate.lower())
                    path = Path(tmp) / candidate
                    path.write_bytes(data)
                    os.utime(path, ns=(1_000_000_000 + i, 1_000_000_000 + i))
                    filenames.append(candidate)
                progress("Parsing measurements")
                result = load_dataset(folder=tmp, force=True, poi_file=poi_path)
                progress("Measurements parsed", len(loaded))
            if not result["meta"]["unique_rows"]:
                raise ValueError("No valid measurement rows found. Check the ZTE export schema.")
            progress("Staging database")
            db_conn = get_postgres_connection()
            try:
                result = stage_dataset_postgres(result, filenames, db_conn)
            finally:
                db_conn.close()
            if not result["meta"]["unique_rows"]:
                raise ValueError("No valid measurement rows found. Check the ZTE export schema.")
            progress("Completed", progress_total, "completed")
        except (ValueError, OSError, LiveMonitoringDriveError) as exc:
            progress("Failed", status="failed")
            current_app.logger.info("Live Monitoring upload rejected: %s", exc)
            error = "Upload rejected: check that files are valid ZTE XLSX exports within the size limits."
            return render_template("live_monitoring.html", result=None, error=error, filenames=filenames), 400
        except Exception:
            current_app.logger.exception("Live Monitoring XLSX processing failed")
            error = "Could not process these exports. Check file format and try again."
            return render_template("live_monitoring.html", result=None, error=error, filenames=filenames), 400
        finally:
            if poi_path:
                try:
                    os.unlink(poi_path)
                except OSError:
                    current_app.logger.warning("Could not remove temporary POI mapping file")

    return render_template("live_monitoring.html", result=result, error=error, filenames=filenames)
