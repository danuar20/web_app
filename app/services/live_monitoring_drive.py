"""Bounded public Google Drive file downloads for Live Monitoring."""
from __future__ import annotations
import re
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_FILES = 20
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")

class LiveMonitoringDriveError(ValueError): pass

def parse_drive_links(text: str) -> list[str]:
    ids = []
    folders = []
    for link in (text or "").splitlines():
        link = link.strip()
        if not link: continue
        try:
            p = urlparse(link)
            allowed = p.scheme == "https" and p.hostname == "drive.google.com" and p.port in (None, 443) and not p.username and not p.password and not p.fragment
        except ValueError: allowed = False
        if not allowed: raise LiveMonitoringDriveError("Only HTTPS public Google Drive file links are accepted.")
        parts = p.path.strip("/").split("/")
        fid = parts[2] if len(parts) in (3,4) and parts[:2] == ["file","d"] and (len(parts)==3 or parts[3]=="view") else None
        if parts == ["open"]:
            vals = parse_qs(p.query).get("id", []); fid = vals[0] if len(vals)==1 else None
        folder_id = parts[2] if len(parts) == 3 and parts[:2] == ["drive", "folders"] else None
        if folder_id and _ID_RE.fullmatch(folder_id):
            folders.append(folder_id)
            continue
        if not fid or not _ID_RE.fullmatch(fid): raise LiveMonitoringDriveError("Invalid Google Drive file or folder link or ID.")
        ids.append(fid)
        if len(ids) + len(folders) > MAX_FILES: raise LiveMonitoringDriveError(f"At most {MAX_FILES} files are allowed.")
    if folders:
        if ids or len(folders) != 1:
            raise LiveMonitoringDriveError("Use one Google Drive folder link by itself.")
        ids.extend(_list_folder_files(folders[0]))
        for fid in ids:
            if not _ID_RE.fullmatch(fid):
                raise LiveMonitoringDriveError("The folder contains a link that is not supported.")
    if not ids: raise LiveMonitoringDriveError("Provide at least one Google Drive file or folder link.")
    if len(ids) > MAX_FILES: raise LiveMonitoringDriveError(f"At most {MAX_FILES} files are allowed.")
    return ids


def _list_folder_files(folder_id: str) -> list[str]:
    """Read public folder listing via Drive's embedded folder view."""
    from urllib.parse import quote
    opener = build_opener(_NoRedirect())
    url = f"https://drive.google.com/embeddedfolderview?id={quote(folder_id)}#list"
    try:
        with opener.open(Request(url), timeout=30) as response:
            page = response.read(2 * 1024 * 1024)
    except (HTTPError, URLError, socket.timeout, TimeoutError) as error:
        raise LiveMonitoringDriveError("Could not read the public Google Drive folder.") from error
    # The rendered embedded folder view identifies files as flip-entry divs;
    # accept only IDs attached to those entries, not unrelated data-id values.
    text = page.decode("utf-8", "replace")
    ids = list(dict.fromkeys(re.findall(r'<div\b(?=[^>]*\bclass="[^"]*\bflip-entry\b[^"]*")(?=[^>]*\bid="entry-([A-Za-z0-9_-]{10,200})")[^>]*>', text)))
    if not ids:
        raise LiveMonitoringDriveError("The folder is empty, inaccessible, or contains no listed files.")
    if len(ids) > MAX_FILES:
        raise LiveMonitoringDriveError(f"At most {MAX_FILES} files are allowed.")
    return ids


def download_drive_files(links: str, progress=None) -> list[tuple[str, bytes]]:
    """Download links and report completed-file count after each successful file."""
    try:
        ids = parse_drive_links(links)
        result = []
        for index, fid in enumerate(ids, 1):
            result.append(_download_one(fid))
            if progress:
                progress(index, len(ids))
        return result
    except (socket.timeout, TimeoutError) as error: raise LiveMonitoringDriveError("Google Drive request timed out.") from error
    except URLError as error: raise LiveMonitoringDriveError("Google Drive request failed; check connectivity and sharing access.") from error

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None

def _download_one(fid: str) -> tuple[str, bytes]:
    opener = build_opener(_NoRedirect())
    try: response = opener.open(Request(f"https://drive.google.com/uc?export=download&id={fid}"), timeout=30)
    except HTTPError as error:
        if error.code not in (301,302,303,307,308): raise LiveMonitoringDriveError(f"Google Drive download failed (HTTP {error.code}). Check sharing access.") from error
        location = error.headers.get("Location", ""); p = urlparse(location)
        if p.scheme != "https" or p.hostname not in {"drive.google.com","drive.usercontent.google.com"} or p.port not in (None,443) or p.username or p.password: raise LiveMonitoringDriveError("Drive returned an unsafe redirect; download refused.") from error
        try: response = opener.open(Request(location), timeout=30)
        except HTTPError as second: raise LiveMonitoringDriveError("Drive returned another redirect/access error; download refused.") from second
    with response:
        try: length = int(response.headers.get("Content-Length", "0"))
        except ValueError: length = 0
        if length > MAX_FILE_BYTES: raise LiveMonitoringDriveError(f"Download exceeds the {MAX_FILE_BYTES} byte limit.")
        body = response.read(MAX_FILE_BYTES + 1)
        if len(body)>MAX_FILE_BYTES: raise LiveMonitoringDriveError(f"Download exceeds the {MAX_FILE_BYTES} byte limit.")
        if "text/html" in response.headers.get("Content-Type", "").lower() or body[:256].lstrip().lower().startswith((b"<html",b"<!doctype html")): raise LiveMonitoringDriveError("Google Drive returned a confirmation/access page, not a file.")
        match = re.search(r'filename="?([^";]+)', response.headers.get("Content-Disposition", ""), re.I)
        if not body: raise LiveMonitoringDriveError("Google Drive returned an empty file.")
        return (match.group(1) if match else "download", body)


