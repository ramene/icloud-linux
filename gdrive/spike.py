#!/usr/bin/env python3
"""gdrive/spike.py — Google Drive bridge spike (cloud-bridge SPEC section 5, SPIKE ONLY).

Installed-app OAuth (headless: prints the auth URL, reads the pasted code), the token
kept at ~/.config/cloud-bridge/gdrive-token.json at mode 0600. Lists My Drive top level,
downloads one file, uploads bridge-spike-<date>.txt into a folder 'cloud-bridge-spike',
saves a changes start token and shows the change the upload produced.

HARD STOP (spec 5.1): nothing here touches Google until the operator creates an OAuth
"Desktop app" client in his own Google Cloud project and its client-secret JSON path is
given via the env var GDRIVE_CLIENT_JSON. Importing this module performs NO network and NO
auth — every Google import is inside a function. A token or secret is NEVER printed; only
paths and file ids are.

  GDRIVE_CLIENT_JSON       (required for the live run) path to the OAuth client JSON
  GDRIVE_DOWNLOAD_NAME     (optional) name of the top-level file to download; else the first file
  CLOUD_BRIDGE_CONFIG      (optional) config dir; default ~/.config/cloud-bridge
  CLOUD_BRIDGE_CACHE_LIMIT (optional) local cache ceiling in bytes; default 50 GiB

Large tree (goal: the account holds up to 5 TB). The spike never walks the whole tree:
  - Lazy listing: one folder's children are fetched on demand and paged (list_children, the
    FUSE readdir unit) — never a recursive crawl of 5 TB.
  - On-demand download: a file's bytes are fetched only when read (get_media / range reads in
    a real FUSE layer), not prefetched.
  - Bounded cache: a local cache dir with a byte ceiling (CLOUD_BRIDGE_CACHE_LIMIT); when it
    would be exceeded, least-recently-used entries are evicted (plan_cache_eviction).
A build NEVER runs directly against the live network mount (that is build-over-network, which
the fleet build law forbids): the mount is the 5 TB surface; builds read through the bounded
local cache, or copy the needed subtree to internal disk first. Flagged to LEAD.
"""
import datetime
import json
import os
import sys
from pathlib import Path

# Full Drive scope keeps the spike to one consent; narrow to drive.readonly + drive.file later.
SCOPES = ["https://www.googleapis.com/auth/drive"]
CONFIG_DIR = Path(os.environ.get("CLOUD_BRIDGE_CONFIG", "~/.config/cloud-bridge")).expanduser()
TOKEN_PATH = CONFIG_DIR / "gdrive-token.json"
START_TOKEN_PATH = CONFIG_DIR / "gdrive-changes.token"
SPIKE_FOLDER = "cloud-bridge-spike"
# Local read-through cache ceiling for the natural-drive mount (default 50 GiB).
CACHE_LIMIT_BYTES = int(os.environ.get("CLOUD_BRIDGE_CACHE_LIMIT", str(50 * 1024**3)))


# --------------------------------------------------------------------------------------
# Pure helpers — unit-tested without Google (spec step 4: token path, change-token storage)
# --------------------------------------------------------------------------------------
def token_path() -> Path:
    return TOKEN_PATH


def start_token_path() -> Path:
    return START_TOKEN_PATH


def spike_upload_name(date: str = None) -> str:
    """The upload's name: bridge-spike-<YYYY-MM-DD>.txt."""
    d = date or datetime.date.today().isoformat()
    return f"bridge-spike-{d}.txt"


def save_token_json(data: str, path: Path = None) -> Path:
    """Write the credentials JSON (creds.to_json()) at mode 0600, creating the dir 0700.

    The file is created with 0600 from the start (os.open), so the refresh token is never
    briefly world-readable. The content is never logged.
    """
    p = Path(path) if path else TOKEN_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
    os.chmod(p, 0o600)
    return p


def load_token_json(path: Path = None):
    """Return the stored credentials JSON string, or None if there is no token yet."""
    p = Path(path) if path else TOKEN_PATH
    if not p.exists():
        return None
    return p.read_text()


def save_start_token(token: str, path: Path = None) -> Path:
    """Persist the changes.list start page token with a saved-at timestamp."""
    p = Path(path) if path else START_TOKEN_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "startPageToken": token,
        "saved": datetime.datetime.utcnow().isoformat() + "Z",
    }))
    return p


def load_start_token(path: Path = None):
    """Return the saved start page token, or None if absent/unreadable."""
    p = Path(path) if path else START_TOKEN_PATH
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()).get("startPageToken")
    except (json.JSONDecodeError, OSError):
        return None


def extract_code(pasted: str) -> str:
    """Accept either a bare auth code or the full redirected http://localhost/?code=... URL."""
    s = (pasted or "").strip()
    if s.startswith("http://") or s.startswith("https://"):
        from urllib.parse import urlparse, parse_qs
        return (parse_qs(urlparse(s).query).get("code") or [""])[0]
    return s


def human_bytes(n) -> str:
    """1500000000 -> '1.4 GiB'. Used to report the 5 TB account in readable units."""
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(n) < 1024.0 or unit == "PiB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def plan_cache_eviction(entries, limit_bytes):
    """Bounded-cache policy for the natural-drive mount (large-tree handling).

    `entries`: [{'id', 'size', 'atime'}]. Return the ids to evict, least-recently-used
    first, so the remaining total stays <= limit_bytes. Empty when already under the ceiling.
    """
    total = sum(int(e["size"]) for e in entries)
    if total <= limit_bytes:
        return []
    evict = []
    for e in sorted(entries, key=lambda x: x["atime"]):
        if total <= limit_bytes:
            break
        evict.append(e["id"])
        total -= int(e["size"])
    return evict


# --------------------------------------------------------------------------------------
# Live flow — needs Google; only reached from main(). Imports are local so `import spike`
# stays network-free and testable without the client JSON.
# --------------------------------------------------------------------------------------
def _client_json_path() -> str:
    p = os.environ.get("GDRIVE_CLIENT_JSON")
    if not p:
        sys.exit(
            "GDRIVE_CLIENT_JSON is not set. STOP (spec 5.1): the operator must create an "
            "OAuth 'Desktop app' client in his Google Cloud project and give its JSON path."
        )
    p = str(Path(p).expanduser())
    if not Path(p).exists():
        sys.exit(f"GDRIVE_CLIENT_JSON path does not exist: {p}")
    return p


def authorize():
    """Return valid Drive credentials: reuse/refresh the saved token, else the headless flow."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow

    tok = load_token_json()
    creds = Credentials.from_authorized_user_info(json.loads(tok), SCOPES) if tok else None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        save_token_json(creds.to_json())
        return creds

    flow = InstalledAppFlow.from_client_secrets_file(_client_json_path(), SCOPES)
    # Headless remote box: we do NOT run a local server. Loopback redirect; the operator
    # authorizes in a browser on another machine and pastes the code (or the redirected URL).
    # (Google retired the OOB "urn:ietf:wg:oauth:2.0:oob" redirect in 2023.)
    flow.redirect_uri = "http://localhost"
    auth_url, _ = flow.authorization_url(
        access_type="offline", prompt="consent", include_granted_scopes="true"
    )
    print("\nOpen this URL in a browser, authorize, then paste the code here")
    print("(or paste the whole redirected http://localhost/?code=... URL):\n")
    print(auth_url + "\n")
    code = extract_code(input("code: "))
    flow.fetch_token(code=code)
    creds = flow.credentials
    save_token_json(creds.to_json())
    print(f"token saved (0600) at {TOKEN_PATH}")  # path only — never the token
    return creds


def service(creds):
    from googleapiclient.discovery import build
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def about_storage(svc):
    """Account storage quota + user — how the spike reports the ~5 TB size."""
    return svc.about().get(
        fields="storageQuota,user(emailAddress,displayName)"
    ).execute()


def list_children(svc, parent_id: str = "root", folders_only: bool = False, page_cap: int = None):
    """Lazy, paged listing of ONE folder's children — the FUSE readdir unit.

    For a 5 TB tree we never crawl recursively: each directory is listed on demand and paged
    (nextPageToken). `page_cap` bounds the spike's own output; a real mount pages fully.
    """
    q = f"'{parent_id}' in parents and trashed=false"
    if folders_only:
        q += " and mimeType='application/vnd.google-apps.folder'"
    out, token, pages = [], None, 0
    while True:
        resp = svc.files().list(
            q=q, pageSize=1000, pageToken=token,
            fields="nextPageToken,files(id,name,mimeType,size)",
        ).execute()
        out.extend(resp.get("files", []))
        token = resp.get("nextPageToken")
        pages += 1
        if not token or (page_cap and pages >= page_cap):
            break
    return out


def list_top(svc):
    """My Drive top level = non-trashed children of 'root' (lazy, paged)."""
    return list_children(svc, "root")


def list_top_folders(svc):
    """Top-level folders only — the natural-drive's first-level directories."""
    return list_children(svc, "root", folders_only=True)


def find_or_create_folder(svc, name: str) -> str:
    q = (f"name='{name}' and mimeType='application/vnd.google-apps.folder' "
         "and trashed=false")
    hit = svc.files().list(q=q, fields="files(id,name)").execute().get("files", [])
    if hit:
        return hit[0]["id"]
    meta = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    return svc.files().create(body=meta, fields="id").execute()["id"]


def download_one(svc, files, dest_dir):
    from googleapiclient.http import MediaIoBaseDownload
    want = os.environ.get("GDRIVE_DOWNLOAD_NAME")
    target = None
    for f in files:
        if f.get("mimeType") == "application/vnd.google-apps.folder":
            continue
        if want and f.get("name") != want:
            continue
        target = f
        break
    if not target:
        print("no downloadable file found at the top level")
        return None
    dest = Path(dest_dir).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / target["name"]
    req = svc.files().get_media(fileId=target["id"])
    with open(out, "wb") as fh:
        dl = MediaIoBaseDownload(fh, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
    print(f"downloaded {target['name']} ({target['id']}) -> {out}")
    return target


def upload_spike(svc, folder_id: str):
    from googleapiclient.http import MediaInMemoryUpload
    name = spike_upload_name()
    body = (f"cloud-bridge gdrive spike {datetime.datetime.utcnow().isoformat()}Z\n").encode()
    media = MediaInMemoryUpload(body, mimetype="text/plain")
    meta = {"name": name, "parents": [folder_id]}
    f = svc.files().create(body=meta, media_body=media, fields="id,name").execute()
    print(f"uploaded {f['name']} -> id {f['id']}")
    return f


def main():
    creds = authorize()
    svc = service(creds)

    # Goal: the account holds up to 5 TB. Report its size + top-level folders.
    about = about_storage(svc)
    q = about.get("storageQuota", {})
    limit = q.get("limit")
    print("\naccount storage:")
    print(f"  used:  {human_bytes(q.get('usage', 0))} (in Drive: {human_bytes(q.get('usageInDrive', 0))})")
    print(f"  limit: {human_bytes(limit) if limit else 'unlimited/pooled'}")
    print(f"  local cache ceiling: {human_bytes(CACHE_LIMIT_BYTES)}")

    folders = list_top_folders(svc)
    print(f"\ntop-level folders ({len(folders)}):")
    for d in folders:
        print(f"  {d['name']}/  {d['id']}")

    files = list_top(svc)
    print(f"\nMy Drive top level ({len(files)} items):")
    for f in files:
        print(f"  {f['name']}  [{f['mimeType']}]  {f['id']}")

    download_one(svc, files, CONFIG_DIR / "cache")

    # Save the changes start token BEFORE the upload, then show the change it produces.
    start = svc.changes().getStartPageToken().execute().get("startPageToken")
    save_start_token(start)
    print(f"\nchanges start token saved -> {start_token_path()}")

    folder_id = find_or_create_folder(svc, SPIKE_FOLDER)
    upload_spike(svc, folder_id)

    saved = load_start_token()
    ch = svc.changes().list(
        pageToken=saved,
        fields="changes(fileId,file(name,id,parents)),newStartPageToken",
    ).execute()
    print(f"\nchanges since {saved}:")
    for c in ch.get("changes", []):
        fo = c.get("file") or {}
        print(f"  changed fileId={c.get('fileId')} name={fo.get('name')}")


if __name__ == "__main__":
    main()
