#!/usr/bin/env python3
"""
reveal.py - unofficial CLI for the Tactacam Reveal cloud.

Main job: download every photo from every camera in a date range.

    python reveal.py login --email you@example.com
    python reveal.py cameras
    python reveal.py download                      # every photo, all cameras
    python reveal.py download --from 2026-11-01 --to 2026-11-24
    python reveal.py download --from 2026-11-01 --camera 860000000000001 --hd-only

This talks to the same private API the account.revealcellcam.com portal uses.
It is not documented by Tactacam and may change without notice.
Not affiliated with or endorsed by Tactacam.

Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE.md):
noncommercial use only. https://polyformproject.org/licenses/noncommercial/1.0.0
Required Notice: Copyright 2026 jrprice78 (https://github.com/jrprice78/reveal_cli)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import getpass
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# --- Config pulled from the Reveal web portal (production, North America) ---
API = "https://api.reveal.ishareit.net/v1"
REGION = "us-east-1"
USER_POOL_ID = "us-east-1_VdSxemNpw"
CLIENT_ID = "6r9tpojvgvkci5trla0ip14mon"
UA = "RevealWeb/5.12.0"

# Guess at the app's identifier; override with --ua once you've seen the real one.
# Captured from the iOS app (Reveal 5.12.1).
MOBILE_UA = os.environ.get(
    "REVEAL_MOBILE_UA", "RevealMobile/5.12.1; Build 6066; OS iOS 27.2.1; Simulator false; Device iPhone18,2")

TOKEN_FILE = Path(os.environ.get("REVEAL_TOKEN_FILE", Path.home() / ".config" / "reveal-cli" / "tokens.json"))
PAGE_SIZE = 100


# ----------------------------------------------------------------- auth ----
def _save_tokens(tok: dict) -> None:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(tok))
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass


def _load_tokens() -> dict:
    if not TOKEN_FILE.exists():
        sys.exit("Not logged in. Run: python reveal.py login --email you@example.com")
    return json.loads(TOKEN_FILE.read_text())


def login(email: str, password: str) -> None:
    # Cognito SRP auth (what the portal's Amplify library uses). The password is
    # never stored; only the tokens Cognito returns are kept.
    from pycognito import Cognito

    u = Cognito(USER_POOL_ID, CLIENT_ID, user_pool_region=REGION, username=email)
    u.authenticate(password=password)
    _save_tokens({
        "access_token": u.access_token,
        "id_token": u.id_token,
        "refresh_token": u.refresh_token,
        "expires_at": time.time() + 3300,
    })
    print(f"Logged in. Tokens saved to {TOKEN_FILE}")


def _refresh(tok: dict) -> dict:
    r = requests.post(
        f"https://cognito-idp.{REGION}.amazonaws.com/",
        headers={
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth",
        },
        data=json.dumps({
            "AuthFlow": "REFRESH_TOKEN_AUTH",
            "ClientId": CLIENT_ID,
            "AuthParameters": {"REFRESH_TOKEN": tok["refresh_token"]},
        }),
        timeout=30,
    )
    if r.status_code != 200:
        sys.exit(f"Session expired ({r.status_code}). Run login again.")
    res = r.json()["AuthenticationResult"]
    tok.update(
        access_token=res["AccessToken"],
        id_token=res.get("IdToken", tok.get("id_token")),
        expires_at=time.time() + int(res.get("ExpiresIn", 3600)) - 120,
    )
    _save_tokens(tok)
    return tok


class Client:
    # client: "web" mimics the portal; "ios" sends the mobile-style headers the
    # portal's own code uses when it runs inside the app (RevealMobile UA plus
    # an X-Auth-IdToken header).
    client = "web"
    mobile_ua = MOBILE_UA

    def __init__(self) -> None:
        self.tok = _load_tokens()
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})

    def _auth(self) -> dict:
        if time.time() > self.tok.get("expires_at", 0):
            self.tok = _refresh(self.tok)
        h = {"Authorization": f"Bearer {self.tok['access_token']}"}
        if self.client == "ios":
            h["Reveal-User-Agent"] = self.mobile_ua
            if self.tok.get("id_token"):
                h["X-Auth-IdToken"] = f"Bearer {self.tok['id_token']}"
        else:
            h["Reveal-User-Agent"] = UA
        return h

    def get(self, path: str, params: dict | None = None) -> dict:
        return self.request("GET", path, params)

    def request(self, method: str, path: str, params: dict | None = None, body=None) -> dict:
        url = path if path.startswith("http") else f"{API}/{path.lstrip('/')}"
        params = {k: v for k, v in (params or {}).items() if v is not None}
        # Only retry GETs on server errors; never re-send a change automatically.
        retry_codes = (429, 500, 502, 503, 504) if method == "GET" else (429,)
        for attempt in range(4):
            r = self.s.request(method, url, params=params, json=body, headers=self._auth(), timeout=60)
            if r.status_code == 401 and attempt == 0:
                self.tok = _refresh(self.tok)
                continue
            if r.status_code in retry_codes:
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            return _json(r)
        r.raise_for_status()
        return _json(r)

    # -- endpoints --
    def cameras(self) -> list[dict]:
        data = self.get("cameras", {"size": 500, "page": 0})
        resp = data.get("response", data)
        return resp.get("cameras", resp if isinstance(resp, list) else [])

    def photos(self, camera_ids: str | None = None, hd_only: bool = False):
        """Yield pages (lists of photo dicts) from photos/v2, following nextToken."""
        key, seen_keys, seen_first = None, set(), set()
        while True:
            data = self.get("photos/v2", {
                "size": PAGE_SIZE,
                "cameraIds": camera_ids,
                "hdPhotos": "true" if hd_only else None,
                "paginationKey": key,
            })
            resp = data.get("response", data)
            page = resp.get("photos", [])
            first = (page[0].get("photoId") or json.dumps(page[0], sort_keys=True)) if page else None
            if first in seen_first:
                return  # server handed back a page we've already seen
            seen_first.add(first)
            yield page
            key = resp.get("nextToken") or resp.get("paginationKey") or resp.get("lastEvaluatedKey")
            if isinstance(key, (dict, list)):
                key = json.dumps(key)
            if not key or key in seen_keys or not page:
                return
            seen_keys.add(key)


def _json(r: requests.Response):
    if not r.content:
        return {"status": r.status_code}
    try:
        return r.json()
    except ValueError:
        return {"status": r.status_code, "text": r.text[:1000]}


def confirm(msg: str, yes: bool) -> None:
    print(msg)
    if yes:
        return
    if input("Proceed? [y/N] ").strip().lower() not in ("y", "yes"):
        sys.exit("Cancelled.")


def resolve_cameras(cl: "Client", ids: list[str] | None) -> list[dict]:
    cams = cl.cameras()
    if not ids:
        return cams
    by_id = {str(c.get("cameraId") or c.get("id")): c for c in cams}
    out, bad = [], []
    for want in ids:
        if want in by_id:
            out.append(by_id[want]); continue
        w = want.lower()
        exact = [c for c in cams if cam_name(c).lower() == w]
        part = exact or [c for c in cams if w in cam_name(c).lower()]
        if len(part) == 1:
            out.append(part[0])
        elif len(part) > 1:
            bad.append(f"'{want}' matches several cameras: " + ", ".join(cam_name(c) for c in part))
        else:
            bad.append(f"no camera with id or name '{want}'")
    if bad:
        sys.exit("\n".join(bad) + "\nRun 'cameras' to list them.")
    seen, uniq = set(), []
    for c in out:
        k = str(c.get("cameraId") or c.get("id"))
        if k not in seen:
            seen.add(k); uniq.append(c)
    return uniq


# -------------------------------------------------------------- helpers ----
def parse_ts(v) -> datetime | None:
    """Photo timestamps may be epoch seconds/ms or ISO strings."""
    if v is None or v == "":
        return None
    # Reveal's photoTimestamp is the camera's local time as MMDDYYYYHHMMSS.
    if isinstance(v, str) and len(v) == 14 and v.isdigit():
        try:
            return datetime.strptime(v, "%m%d%Y%H%M%S").astimezone()
        except ValueError:
            pass
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
        n = float(v)
        if n > 1e11:  # milliseconds
            n /= 1000
        return datetime.fromtimestamp(n, tz=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


TIME_KEYS = ("photoDateUtc", "photoTimestamp", "photoDateTime", "dateTaken", "takenAt", "captureTime", "capturedTimestamp",
             "timestamp", "date", "createdTimestamp", "createdAt", "createdDate", "uploadedAt")


def photo_time(p: dict) -> datetime | None:
    for k in TIME_KEYS:
        d = parse_ts(p.get(k))
        if d:
            return d
    # Fall back to any field that looks like a time, including inside "metadata".
    pools = [p] + [v for v in p.values() if isinstance(v, dict)]
    for pool in pools:
        for k, v in pool.items():
            if re.search(r"time|date|taken|captured|created", k, re.I) and not isinstance(v, (dict, list)):
                d = parse_ts(v)
                if d and d.year >= 2015:
                    return d
    return None


def uploaded_ms(p: dict) -> int | None:
    """When the photo reached Reveal's servers (epoch ms). The photo list is
    sorted by this, newest first, and it's what nextToken pages by."""
    for k in ("createdTimestamp", "lastSyncedTimestamp"):
        v = p.get(k)
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            n = int(v)
            return n if n > 1e11 else n * 1000
        if isinstance(v, str):
            d = parse_ts(v)
            if d:
                return int(d.timestamp() * 1000)
    return None


STATE_NAME = ".reveal-state.json"
OVERLAP_MS = 6 * 3600 * 1000  # re-check the last 6h of uploads each run, in case of stragglers


def load_state(base: Path) -> dict:
    f = base / STATE_NAME
    if f.exists():
        return json.loads(f.read_text())
    return {}


def save_state(base: Path, st: dict) -> None:
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (STATE_NAME + ".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(base / STATE_NAME)


def photo_url(p: dict, prefer_hd: bool = True) -> str | None:
    keys = ["hdPhotoUrl", "hdUrl", "photoUrl", "url", "imageUrl", "fullUrl", "originalUrl", "signedUrl"]
    if not prefer_hd:
        keys = keys[2:] + keys[:2]
    for k in keys:
        if isinstance(p.get(k), str) and p[k].startswith("http"):
            return p[k]
    # Fall back to any http(s) link that isn't a thumbnail or video.
    cands = [(k, v) for k, v in p.items() if isinstance(v, str) and v.startswith("http")]
    cands.sort(key=lambda kv: (("thumb" in kv[0].lower()) or ("video" in kv[0].lower()),
                               not (prefer_hd and "hd" in kv[0].lower())))
    return cands[0][1] if cands else None


def cam_name(c: dict) -> str:
    for k in ("name", "cameraName", "displayName", "nickname", "label"):
        if c.get(k):
            return str(c[k])
    return str(c.get("cameraId") or c.get("id") or "camera")


def redact_sample(p):
    if isinstance(p, dict):
        return {k: redact_sample(v) for k, v in p.items()}
    if isinstance(p, list):
        return [redact_sample(v) for v in p[:3]]
    if isinstance(p, str) and p.startswith("http"):
        return p.split("?")[0][:80] + ("?…" if "?" in p else "")
    return p


def safe(s: str) -> str:
    return re.sub(r"[^\w.\-() ]+", "_", s).strip() or "unnamed"


def local_day(s: str, end: bool = False) -> datetime:
    d = datetime.strptime(s, "%Y-%m-%d").astimezone()  # local timezone
    return d + timedelta(days=1) if end else d


# ------------------------------------------------------------- commands ----
def cmd_login(a):
    email = a.email or input("Email: ")
    login(email, getpass.getpass("Password: "))


def cmd_logout(a):
    TOKEN_FILE.unlink(missing_ok=True)
    print("Logged out.")


def cmd_cameras(a):
    cams = Client().cameras()
    if a.json:
        print(json.dumps(cams, indent=2))
        return
    for c in cams:
        print(f"{c.get('cameraId') or c.get('id')}\t{cam_name(c)}")
    print(f"\n{len(cams)} camera(s)")


def cmd_inspect(a):
    """Show what photo records look like and how the script reads them."""
    cl = Client()
    data = cl.get("photos/v2", {"size": a.size, "cameraIds": ",".join(a.camera) if a.camera else None})
    resp = data.get("response", data)
    photos = resp.get("photos", []) if isinstance(resp, dict) else []
    print("Top-level response keys:", list(data.keys()))
    if isinstance(resp, dict):
        print("Response keys:", {k: (v if not isinstance(v, (list, dict)) else type(v).__name__)
                                 for k, v in resp.items() if k != "photos"})
    print(f"Photos in this page: {len(photos)}\n")
    for p in photos:
        t = photo_time(p)
        print(json.dumps(redact_sample(p), indent=2))
        print(f"  -> script reads time as: {t.astimezone() if t else None}")
        print(f"  -> script reads link as: {redact_sample(photo_url(p) or '')}\n")


# ------------------------------------------------------------- settings ----
# The app changes settings with POST /cameras/{id} {"settings": [...]}, sending
# the camera's whole settings list back with the changed items updated. Each
# item looks like {"option": "Flash Power", "code": "1#", "function": "High",
# "options": [{"key": "High", "value": "1#"}, {"key": "Low", "value": "2#"}]}.

RISKY = {  # option -> values that can cut the camera off from you
    "FTP": {"OFF"},
    "Motion Sensitivity": {"OFF"},
    "SD Loop": {"OFF"},
}


def get_settings(cl: "Client", cid: str) -> tuple[dict, list]:
    cam = cl.get(f"cameras/{cid}")
    cam = cam.get("response", cam)
    return cam, cam.get("settings") or []


def _current_key(item: dict) -> str | None:
    for o in item.get("options", []):
        if o.get("value") == item.get("code"):
            return o.get("key")
    return None


def _display(item: dict) -> str:
    f = item.get("function")
    if f:
        return str(f)
    return str(item.get("code", "")).rstrip("#")


def _has_range(item: dict) -> bool:
    return any(o.get("key") == "Range" for o in item.get("options", []))


RANGE_PATTERNS = [r"\d{2}:\d{2}:\d{2}", r"\d{2}:\d{2}-\d{2}:\d{2}", r"\d{2}:\d{2}", r"\d{1,4}"]


def apply_setting(item: dict, value: str) -> dict:
    """Return a copy of item set to value, or raise ValueError with the choices."""
    new = json.loads(json.dumps(item))
    opts = [o for o in item.get("options", []) if o.get("key") not in ("Range",)]
    has_range = _has_range(item)
    v = value.strip()

    # Match an option key, case-insensitively. Video Length's keys are "10s"/"15s"
    # but its function is "10"/"15", so also accept the key minus that suffix.
    cur_key, cur_fn = _current_key(item), item.get("function")
    suffix = cur_key[len(cur_fn):] if cur_key and cur_fn and cur_key.startswith(cur_fn) else ""
    for o in opts:
        k = o.get("key", "")
        if has_range and k == "ON":
            continue  # "ON" alone is ambiguous for range settings; a range value is needed
        bare = k[: -len(suffix)] if suffix and k.endswith(suffix) else k
        if v.lower() in (k.lower(), bare.lower()):
            new["code"] = o["value"]
            if "function" in item or True:
                new["function"] = bare
            return new

    if has_range and any(re.fullmatch(p, v) for p in RANGE_PATTERNS):
        cur = str(item.get("code", "")).rstrip("#")
        # Keep the same shape as the current value when there is one (e.g. HH:MM:SS).
        if cur not in ("OFF", "ON", "", "null") and re.sub(r"\d", "0", cur) != re.sub(r"\d", "0", v):
            raise ValueError(f"expected the same format as the current value '{cur}'")
        new["code"] = v + "#"
        if "function" in item:
            new["function"] = v
        return new

    choices = [o.get("key") for o in opts if not (has_range and o.get("key") == "ON")]
    if has_range:
        choices.append("a value like " + (str(item.get("code", "")).rstrip("#") or "HH:MM"))
    raise ValueError("choose one of: " + ", ".join(map(str, choices)))


def cmd_settings_show(a):
    cl = Client()
    for c in resolve_cameras(cl, a.camera):
        cid = str(c.get("cameraId"))
        cam, items = get_settings(cl, cid)
        print(f"\n{cam_name(cam)}  ({cid}, hardware {cam.get('hardwareVersion', '?')})")
        if a.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            continue
        for it in items:
            if it.get("option") == "Reserved settings":
                continue
            choices = [o.get("key") for o in it.get("options", [])]
            print(f"  {it.get('option', ''):22} {_display(it):18} [{' | '.join(map(str, choices))}]")


def cmd_settings_export(a):
    """Write one camera's settings as an editable Option=Value file."""
    cl = Client()
    cam = resolve_cameras(cl, [a.camera])[0]
    c, items = get_settings(cl, str(cam.get("cameraId")))
    lines = [f"# Settings from {cam_name(c)} ({c.get('cameraId')}, hardware {c.get('hardwareVersion', '?')})",
             "# Edit or delete lines, then apply with:",
             "#   python reveal.py settings set --file THIS_FILE --all",
             "# Lines starting with # are ignored. Allowed values are listed after each setting.", ""]
    for it in items:
        if it.get("option") == "Reserved settings":
            continue
        choices = " | ".join(str(o.get("key")) for o in it.get("options", []))
        lines.append(f"{it['option']}={_display(it)}".ljust(40) + f"  # {choices}")
    text = "\n".join(lines) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"Saved {a.out}")
    else:
        print(text, end="")


def cmd_settings_set(a):
    cl = Client()
    Client.client = "ios"  # send exactly what the app sends
    pairs = []
    lines = list(a.changes)
    if a.file:
        for ln in Path(a.file).read_text(encoding="utf-8").splitlines():
            ln = ln.split("#", 1)[0].strip() if not ln.lstrip().startswith("#") else ""
            if ln:
                lines.append(ln)
    if not lines:
        sys.exit('No changes given. Pass "Option=Value" items and/or --file settings.txt')
    for kv in lines:
        if "=" not in kv:
            sys.exit(f"Bad change '{kv}'. Use \"Option=Value\", e.g. \"Flash Power=Low\".")
        k, v = kv.split("=", 1)
        pairs.append((k.strip(), v.strip()))

    if not a.camera and not a.all:
        sys.exit("Say which cameras: --camera ID (repeatable) or --all.")
    cams = resolve_cameras(cl, None if a.all else a.camera)

    plan = []  # (cid, name, new_items, [(option, old, new)])
    problems = []
    for c in cams:
        cid = str(c.get("cameraId"))
        cam, items = get_settings(cl, cid)
        new_items = json.loads(json.dumps(items))
        diffs = []
        for opt, val in pairs:
            idx = next((i for i, it in enumerate(items) if str(it.get("option", "")).lower() == opt.lower()), None)
            if idx is None:
                names = sorted({str(it.get('option')) for it in items if it.get('option') != 'Reserved settings'})
                problems.append(f"{cam_name(cam)}: no setting called '{opt}'. Settings: {', '.join(names)}")
                continue
            try:
                upd = apply_setting(items[idx], val)
            except ValueError as e:
                problems.append(f"{cam_name(cam)}: {items[idx]['option']}: {e}")
                continue
            if upd != items[idx]:
                new_items[idx] = upd
                diffs.append((items[idx]["option"], _display(items[idx]), _display(upd)))
        if diffs:
            plan.append((cid, cam_name(cam), new_items, diffs,
                         next((_display(it) for it in items if it.get("option") == "Settings Check"), "?")))

    if problems:
        print("Can't apply:")
        for p in problems:
            print("  " + p)
        sys.exit(1)
    if not plan:
        print("Nothing to change; the cameras already have those values.")
        return

    risky = [(n, o, new) for _, n, _, d, _ in plan for o, _, new in d if new.upper() in RISKY.get(o, set())]
    print("Planned changes:")
    for cid, name, _, diffs, check in plan:
        print(f"  {name} ({cid})  [Settings Check: {check}]")
        for o, old, new in diffs:
            print(f"      {o}: {old} -> {new}")
    if risky and not a.force:
        print("\nThese could stop the camera from capturing or sending photos:")
        for n, o, new in risky:
            print(f"  {n}: {o} -> {new}")
        sys.exit("Re-run with --force if you really mean it.")
    confirm("\nSend these changes?", a.yes)

    for cid, name, new_items, diffs, check in plan:
        res = cl.request("POST", f"cameras/{cid}", body={"settings": new_items})
        got = (res.get("response") or {}).get("settings") or []
        by_opt = {it.get("option"): it for it in got}
        ok = all(by_opt.get(o, {}).get("code") == next(it["code"] for it in new_items if it.get("option") == o)
                 for o, _, _ in diffs) if got else res.get("messageCode") == "Success"
        print(f"  {name}: {'saved' if ok else 'server did not confirm - check with settings show'}"
              + ("" if check == "Instant" else f" (applies at the camera's next {check.lower()} check-in)"))


# --------------------------------------------------------------- delete ----
def downloaded_ids(folder: Path) -> dict[str, Path]:
    """Photo ID -> local file for photos safely on disk under folder, from the
    manifest.csv files each pull writes (only rows whose file still exists)."""
    ids: dict[str, Path] = {}
    for man in folder.rglob("manifest.csv"):
        try:
            with open(man, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    p = man.parent / row.get("file", "")
                    if row.get("photo_id") and p.is_file() and p.stat().st_size > 0:
                        ids[row["photo_id"]] = p
        except (OSError, csv.Error):
            continue
    return ids


def cmd_delete(a):
    cl = Client()
    Client.client = "ios"
    if not (a.date_from or a.date_to or a.older_than is not None):
        sys.exit("Say which photos: --from/--to dates and/or --older-than DAYS. (No 'delete everything' default.)")
    start = local_day(a.date_from) if a.date_from else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = local_day(a.date_to, end=True) if a.date_to else datetime.now().astimezone() + timedelta(days=1)
    if a.older_than is not None:
        end = min(end, datetime.now().astimezone() - timedelta(days=a.older_than))
    if end <= start:
        sys.exit("That date range is empty.")

    cams = resolve_cameras(cl, a.camera)
    names = {str(c.get("cameraId")): cam_name(c) for c in cams}
    cam_filter = ",".join(names) if a.camera else None
    safe_ids = None
    if a.only_downloaded:
        root = Path(a.only_downloaded).expanduser()
        if not root.is_dir():
            sys.exit(f"Folder not found: {root}")
        safe_ids = downloaded_ids(root)
        print(f"Found {len(safe_ids)} downloaded photos in {root}")

    print(f"Photos taken {start:%Y-%m-%d} -> {(end - timedelta(seconds=1)):%Y-%m-%d %H:%M}"
          f"  | cameras: {', '.join(names.values()) if a.camera else f'all ({len(cams)})'}")
    targets, not_backed_up, not_mine, scanned = [], 0, 0, 0
    for page in cl.photos(cam_filter):
        scanned += len(page)
        times = [photo_time(p) for p in page]
        for p, t in zip(page, times):
            if t is None or not (start <= t < end):
                continue
            if str(p.get("cameraId")) not in names:
                continue
            if p.get("ownershipType", "self") != "self":
                not_mine += 1
                continue
            pid = str(p.get("photoId") or "")
            if not pid:
                continue
            if safe_ids is not None and pid not in safe_ids:
                not_backed_up += 1
                continue
            targets.append((pid, p, t))
        print(f"\r  scanned {scanned} photos, {len(targets)} to delete", end="", flush=True)
        known = [t for t in times if t]
        if known and known[0] >= known[-1] and all(t < start for t in known):
            break
        if a.limit and len(targets) >= a.limit:
            targets = targets[: a.limit]
            break
    print()

    if not_backed_up:
        print(f"Skipping {not_backed_up} photo(s) that aren't in the downloaded folder.")
    if not_mine:
        print(f"Skipping {not_mine} photo(s) from cameras shared with you.")
    if not targets:
        print("Nothing to delete.")
        return

    by_cam: dict[str, int] = {}
    for _, p, _ in targets:
        n = names.get(str(p.get("cameraId")), str(p.get("cameraId")))
        by_cam[n] = by_cam.get(n, 0) + 1
    print(f"\n{len(targets)} photo(s) would be deleted from the Reveal cloud:")
    for n, k in sorted(by_cam.items()):
        print(f"  {n}: {k}")
    ts = sorted(t for _, _, t in targets)
    print(f"  taken between {ts[0].astimezone():%Y-%m-%d %H:%M} and {ts[-1].astimezone():%Y-%m-%d %H:%M}")
    for pid, p, t in targets[:5]:
        print(f"    e.g. {t.astimezone():%Y-%m-%d %H:%M}  {pid}")

    if a.report is not None:
        rpt = Path(a.report or f"reveal-delete-preview_{datetime.now():%Y-%m-%d_%H%M%S}.csv").expanduser()
        rpt.parent.mkdir(parents=True, exist_ok=True)
        with open(rpt, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["camera", "taken_local", "uploaded_local", "photo_id", "filename",
                        "hd_in_cloud", "backed_up", "local_file"])
            for pid, p, t in sorted(targets, key=lambda x: (names.get(str(x[1].get("cameraId")), ""), x[2])):
                up = uploaded_ms(p)
                local = (safe_ids or {}).get(pid)
                w.writerow([names.get(str(p.get("cameraId")), p.get("cameraId")),
                            t.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                            datetime.fromtimestamp(up / 1000).astimezone().strftime("%Y-%m-%d %H:%M:%S") if up else "",
                            pid, p.get("filename", ""), "yes" if p.get("hdPhoto") else "no",
                            "yes" if local else ("unknown" if safe_ids is None else "no"),
                            str(local) if local else ""])
        print(f"\nReport: {rpt.resolve()}  ({len(targets)} rows)")

    if not a.yes_delete:
        print("\nPreview only - nothing was deleted. Add --yes-delete to delete these.")
        return

    print("\nThis can't be undone. (Originals stay on each camera's SD card until overwritten.)")
    if a.confirm_count is not None:
        if a.confirm_count != len(targets):
            sys.exit(f"--confirm-count {a.confirm_count} doesn't match {len(targets)} photos; nothing deleted.")
    else:
        typed = input(f"Type {len(targets)} to delete them: ").strip()
        if typed != str(len(targets)):
            sys.exit("Count didn't match; nothing deleted.")

    log_dir = Path(a.only_downloaded).expanduser() if a.only_downloaded else Path.cwd()
    log = log_dir / "reveal-deleted.log"
    ok = fail = 0
    with open(log, "a", encoding="utf-8") as lf:
        for i, (pid, p, t) in enumerate(targets, 1):
            try:
                res = cl.request("DELETE", f"photos/{requests.utils.quote(pid, safe='')}")
                good = not isinstance(res, dict) or res.get("messageCode", "Success") in ("Success", None) \
                    or res.get("status") in (200, 204)
            except requests.HTTPError as e:
                good, res = False, {"error": e.response.status_code}
            if good:
                ok += 1
                lf.write(f"{datetime.now().astimezone().isoformat()}\tdeleted\t{pid}\t{t.astimezone().isoformat()}"
                         f"\t{names.get(str(p.get('cameraId')), '')}\n")
            else:
                fail += 1
                lf.write(f"{datetime.now().astimezone().isoformat()}\tFAILED\t{pid}\t{json.dumps(res)[:200]}\n")
            print(f"\r  {i}/{len(targets)}  deleted {ok}  failed {fail}", end="", flush=True)
    print(f"\nDone. Log: {log}")
    if fail:
        sys.exit(2)


# ------------------------------------------------------------------- HD ----
# HD originals live on the camera's SD card. POST /photos/batchHdPhotoRequest
# asks the cameras to upload them at their next check-in; after that the photo
# record shows hdPhoto: true and appears in the hdPhotos=true list.
HD_BATCH = 25
HD_STATE = ".reveal-hd-state.json"


def select_photos(cl, a, hd_list=False):
    """Photos matching --from/--to/--camera/--photo-id/--limit, newest first."""
    start = local_day(a.date_from) if a.date_from else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = local_day(a.date_to, end=True) if a.date_to else datetime.now().astimezone() + timedelta(days=1)
    cams = resolve_cameras(cl, a.camera)
    names = {str(c.get("cameraId")): cam_name(c) for c in cams}
    want_ids = set(a.photo_id or [])
    out, scanned = [], 0
    for page in cl.photos(",".join(names) if a.camera else None, hd_only=hd_list):
        scanned += len(page)
        times = [photo_time(p) for p in page]
        for p, t in zip(page, times):
            if t is None or not (start <= t < end) or str(p.get("cameraId")) not in names:
                continue
            if want_ids and str(p.get("photoId")) not in want_ids and str(p.get("filename")) not in want_ids:
                continue
            out.append((p, t))
        print(f"\r  scanned {scanned} photos, {len(out)} match", end="", flush=True)
        known = [t for t in times if t]
        if known and known[0] >= known[-1] and all(t < start for t in known):
            break
        if want_ids and len(out) >= len(want_ids):
            break
        if a.limit and len(out) >= a.limit:
            out = out[: a.limit]
            break
    print()
    return out, names


def _hd_result(res) -> dict:
    """Parse batchHdPhotoRequest's reply: counts plus refused/discarded id lists."""
    r = res.get("response") if isinstance(res, dict) and isinstance(res.get("response"), dict) else (res or {})
    return {"requested": int(r.get("photosRequested") or 0),
            "refused": list(r.get("photosRefusedIds") or []),
            "discarded": list(r.get("photosDiscardedIds") or []),
            "ok": r.get("success", True) is not False}


def jpeg_size(path: Path) -> tuple[int, int] | None:
    """Width/height from a JPEG header, without extra libraries."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return None
            while True:
                b = f.read(1)
                while b and b != b"\xff":
                    b = f.read(1)
                while b == b"\xff":
                    b = f.read(1)
                if not b:
                    return None
                marker = b[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue
                seg = int.from_bytes(f.read(2), "big")
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    f.read(1)
                    h = int.from_bytes(f.read(2), "big")
                    w = int.from_bytes(f.read(2), "big")
                    return w, h
                f.seek(seg - 2, 1)
    except OSError:
        return None


FULL_ID = re.compile(r"^\d{8,}-.+\.\w+$")  # e.g. 860000000000001-100-2-11252026105648-W1000308.JPG


def read_ids_file(path: str) -> list[tuple[str, str]]:
    """Rows of (camera, id). Accepts a header (camera/camera_name/camera_id,
    photo_id/id/filename) or plain 'camera,id' lines. # starts a comment."""
    rows = []
    with open(Path(path).expanduser(), newline="", encoding="utf-8-sig") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    data = list(csv.reader(lines))
    if not data:
        return rows
    head = [h.strip().lower() for h in data[0]]
    cam_cols = [i for i, h in enumerate(head) if h in ("camera", "camera_name", "camera_id", "cam")]
    id_cols = [i for i, h in enumerate(head) if h in ("photo_id", "id", "filename", "photo", "file")]
    if id_cols:
        ci, ii, body = (cam_cols[0] if cam_cols else None), id_cols[0], data[1:]
    else:
        ci, ii, body = 0, 1, data
    for r in body:
        if len(r) == 1 and FULL_ID.match(r[0].strip()):
            rows.append(("", r[0].strip()))
            continue
        if len(r) <= ii:
            continue
        cam = r[ci].strip() if ci is not None and ci < len(r) else ""
        ident = r[ii].strip()
        if ident:
            rows.append((cam, ident))
    return rows


def lookup_ids(cl, a):
    """Resolve --photo-id / --ids-file entries to photo records, unambiguously.
    Returns (picked [(photo, time)], names, problems)."""
    all_cams = cl.cameras()
    names = {str(c.get("cameraId")): cam_name(c) for c in all_cams}
    entries: list[tuple[str, str]] = []  # (camera text, id)
    if a.photo_id:
        bare = [x for x in a.photo_id if not FULL_ID.match(x)]
        if bare and len(a.camera or []) != 1:
            sys.exit("Camera file numbers like W1000262 repeat across cameras, so give exactly one --camera "
                     "with them (or use the full photo ID from manifest.csv).")
        for x in a.photo_id:
            entries.append(((a.camera or [""])[0] if not FULL_ID.match(x) else "", x))
    if a.ids_file:
        entries += read_ids_file(a.ids_file)

    problems, full, bare_by_cam = [], [], {}
    for cam_txt, ident in entries:
        ident = ident.strip()
        if FULL_ID.match(ident):
            full.append(ident)
            continue
        stem = os.path.splitext(ident)[0] if ident.lower().endswith((".jpg", ".jpeg")) else ident
        if not cam_txt:
            problems.append(f"{ident}: needs a camera (file numbers repeat across cameras)")
            continue
        w = cam_txt.lower()
        match = [cid for cid, n in names.items() if cid == cam_txt or n.lower() == w] or \
                [cid for cid, n in names.items() if w in n.lower()]
        if len(match) != 1:
            problems.append(f"{ident}: camera '{cam_txt}' " + ("matches several cameras" if match else "not found"))
            continue
        bare_by_cam.setdefault(match[0], set()).add(stem)

    picked, seen = [], set()
    for pid in dict.fromkeys(full):
        try:
            res = cl.get(f"photos/{requests.utils.quote(pid, safe='')}")
        except requests.HTTPError as e:
            problems.append(f"{pid}: not found ({e.response.status_code})")
            continue
        r = res.get("response", res)
        p = r.get("photo", r) if isinstance(r, dict) else None
        t = photo_time(p) if p else None
        if not p or not t:
            problems.append(f"{pid}: not found")
            continue
        if pid not in seen:
            seen.add(pid)
            picked.append((p, t))

    start = local_day(a.date_from) if getattr(a, "date_from", None) else None
    for cid, wanted in bare_by_cam.items():
        found: dict[str, tuple] = {}
        for page in cl.photos(cid):
            times = [photo_time(p) for p in page]
            for p, t in zip(page, times):
                fn = str(p.get("filename") or "")
                if fn in wanted and fn not in found and t:
                    found[fn] = (p, t)  # newest match wins
            if len(found) == len(wanted):
                break
            known = [t for t in times if t]
            if start and known and known[0] >= known[-1] and all(t < start for t in known):
                break
        for fn in sorted(wanted - set(found)):
            problems.append(f"{names[cid]} {fn}: not found" + (" (since --from)" if start else ""))
        for fn, (p, t) in found.items():
            pid = str(p.get("photoId"))
            if pid not in seen:
                seen.add(pid)
                picked.append((p, t))
    return picked, names, problems


def cmd_hd_request(a):
    cl = Client()
    Client.client = "ios"
    if not (a.date_from or a.date_to or a.photo_id or a.ids_file or a.limit):
        sys.exit("Say which photos: --photo-id, --ids-file, --from/--to dates, or --limit N (newest N).")
    problems = []
    if a.photo_id or a.ids_file:
        picked, names, problems = lookup_ids(cl, a)
        for pr in problems:
            print("  skipped: " + pr)
    else:
        picked, names = select_photos(cl, a)
    todo = [(p, t) for p, t in picked if not p.get("hdPhoto")]
    have = len(picked) - len(todo)
    if have:
        print(f"{have} already have an HD copy; skipping those (use 'hd download' to get them).")
    if not todo:
        print("Nothing to request.")
        if problems:
            sys.exit(3)
        return
    by_cam: dict[str, int] = {}
    for p, _ in todo:
        n = names.get(str(p.get("cameraId")), "?")
        by_cam[n] = by_cam.get(n, 0) + 1
    print(f"\nRequest HD for {len(todo)} photo(s):")
    for n, k in sorted(by_cam.items()):
        print(f"  {n}: {k}")
    confirm("Cameras upload the originals at their next check-in.", a.yes)

    requested, refused_ids, discarded_ids = 0, [], []
    for i in range(0, len(todo), HD_BATCH):
        batch = todo[i:i + HD_BATCH]
        ids = [str(p["photoId"]) for p, _ in batch]
        res = _hd_result(cl.request("POST", "photos/batchHdPhotoRequest", body={"photoIds": ids}))
        if not res["ok"]:
            sys.exit(f"The server didn't accept the request: {json.dumps(res)[:300]}")
        requested += res["requested"]
        refused_ids += res["refused"]
        discarded_ids += res["discarded"]
        print(f"\r  requested {requested}/{len(todo)}", end="", flush=True)
    print()
    if discarded_ids:
        print(f"{len(discarded_ids)} discarded by Reveal (often already requested or no longer on the camera):")
        for x in discarded_ids[:10]:
            print(f"    {x}")
    if refused_ids:
        print(f"{len(refused_ids)} refused (check your plan's HD allowance):")
        for x in refused_ids[:10]:
            print(f"    {x}")
    sent, refused = requested, len(refused_ids)
    if problems:
        print(f"{len(problems)} entr{'y' if len(problems) == 1 else 'ies'} couldn't be matched (listed above).")
    print(f"\nDone. {sent} HD request(s) accepted" + (f", {refused} refused." if refused else ".")
          + "\nRun 'hd download' after the cameras' next check-in to get them.")
    if problems:
        sys.exit(3)


def cmd_hd_download(a):
    cl = Client()
    Client.client = "ios"
    base = Path(a.out).expanduser()
    st_file = base / HD_STATE
    got = set(json.loads(st_file.read_text()).get("downloaded", [])) if st_file.exists() else set()
    picked, names = select_photos(cl, a, hd_list=True)
    todo = []
    out = base / "HD"
    for p, t in picked:
        pid = str(p.get("photoId"))
        if not p.get("hdPhoto", True) or (pid in got and not a.again):
            continue
        url = photo_url(p, prefer_hd=True)
        if not url:
            continue
        stem = str(p.get("filename") or pid)
        stem = os.path.splitext(stem)[0] if stem.lower().endswith((".jpg", ".jpeg")) else stem
        ext = os.path.splitext(url.split("?")[0])[1] or ".jpg"
        # Same name as the original from 'download', so the two can be matched.
        dest = out / safe(names.get(str(p.get("cameraId"))) or p.get("cameraName") or "camera") \
            / safe(f"{t.astimezone():%Y-%m-%d_%H%M%S}_{stem}{ext}")
        if dest.exists() and pid not in got and not a.again:
            got.add(pid)
            continue
        todo.append((url, dest, p, t))
    if not todo:
        print("No new HD photos. (HD copies arrive after the camera's next check-in.)")
        return
    if a.dry_run:
        for _, d, _, _ in todo:
            print(d)
        print(f"{len(todo)} HD photo(s) would be downloaded.")
        return
    ok = fail = notyet = 0
    for i, (url, dest, p, t) in enumerate(todo, 1):
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with requests.get(url, stream=True, timeout=180) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
            z = jpeg_size(tmp)
            if z and max(z) <= 1280:
                tmp.unlink(missing_ok=True)  # not the HD original yet; try again next run
                notyet += 1
            else:
                tmp.replace(dest)
                ok += 1
                got.add(str(p.get("photoId")))
        except requests.RequestException:
            fail += 1
        print(f"\r  {i}/{len(todo)}  downloaded {ok}  failed {fail}", end="", flush=True)
    print()
    if notyet:
        print(f"{notyet} came back at standard size (not the HD original yet); they'll be retried next run.")
    sizes = [jpeg_size(d) for _, d, p, _ in todo if d.exists() and str(p.get("photoId")) in got]
    sizes = [z for z in sizes if z]
    if sizes:
        big = max(sizes, key=lambda z: z[0] * z[1])
        print(f"HD image size: {big[0]}x{big[1]}")
    out.mkdir(parents=True, exist_ok=True)
    man = out / "manifest.csv"
    new_man = not man.exists()
    with open(man, "a", newline="") as f:
        w = csv.writer(f)
        if new_man:
            w.writerow(["file", "camera_id", "camera_name", "taken_local", "photo_id", "width", "height",
                        "downloaded_local"])
        for _, d, p, t in todo:
            if d.exists() and str(p.get("photoId")) in got:
                cid = str(p.get("cameraId", ""))
                z = jpeg_size(d) or ("", "")
                w.writerow([d.relative_to(out), cid, names.get(cid, ""), t.astimezone().isoformat(),
                            p.get("photoId", ""), z[0], z[1], datetime.now().astimezone().isoformat()])
    tmp_state = base / (HD_STATE + ".tmp")
    tmp_state.write_text(json.dumps({"downloaded": sorted(got)}))
    tmp_state.replace(st_file)
    if ok:
        print(f"Saved {ok} HD photo(s) to {out.resolve()}")
    if fail:
        print("Some failed; run 'hd download' again to retry them.")
        sys.exit(2)


# ------------------------------------------------------------- location ----
# The app sets a camera's map pin with POST /cameras/{id}
# {"gps": {"latitude": "45.12345", "longitude": "-90.12345"}} (strings, 5 decimals).
# GET /cameras/{id} returns it as "gps" with a lastUpdatedTimestamp.
import math


def _gps_of(cam: dict):
    g = cam.get("gps") or {}
    try:
        return float(g["latitude"]), float(g["longitude"]), g.get("lastUpdatedTimestamp")
    except (KeyError, TypeError, ValueError):
        return None


def _gps_switch_on(cam: dict) -> bool:
    return any(s.get("option") == "GPS Switch" and str(s.get("function", "")).upper() == "ON"
               for s in cam.get("settings") or [])


def _miles(a, b) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _parse_coords(lat, lon, at):
    if at:
        parts = [x for x in re.split(r"[,\s]+", at.strip()) if x]
        if len(parts) != 2:
            raise ValueError(f"'{at}' isn't 'latitude, longitude'")
        lat, lon = parts
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        raise ValueError("latitude and longitude must be numbers, e.g. 45.12345 and -90.12345")
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        raise ValueError(f"{la}, {lo} is not a valid location")
    if la == 0 and lo == 0:
        raise ValueError("0, 0 is not a real camera location")
    return round(la, 5), round(lo, 5)


def cmd_location_show(a):
    cl = Client()
    Client.client = "ios"
    for c in resolve_cameras(cl, a.camera):
        cid = str(c.get("cameraId"))
        cam = cl.get(f"cameras/{cid}")
        cam = cam.get("response", cam)
        g = _gps_of(cam)
        line = f"{cam_name(cam):22} {cid}  "
        if g:
            when = parse_ts(g[2])
            line += f"{g[0]:.5f}, {g[1]:.5f}" + (f"   (set {when.astimezone():%Y-%m-%d %H:%M})" if when else "")
            if a.links:
                line += f"\n{'':24}https://maps.google.com/?q={g[0]:.5f},{g[1]:.5f}"
        else:
            line += "no map pin"
        if _gps_switch_on(cam):
            line += "   [camera GPS is ON]"
        print(line)


def cmd_location_export(a):
    cl = Client()
    Client.client = "ios"
    out = Path(a.out).expanduser()
    rows = []
    for c in resolve_cameras(cl, a.camera):
        cid = str(c.get("cameraId"))
        cam = cl.get(f"cameras/{cid}")
        cam = cam.get("response", cam)
        g = _gps_of(cam)
        when = parse_ts(g[2]) if g else None
        rows.append([cam_name(cam), cid,
                     f"{g[0]:.5f}" if g else "", f"{g[1]:.5f}" if g else "",
                     when.astimezone().strftime("%Y-%m-%d %H:%M") if when else "",
                     f"https://maps.google.com/?q={g[0]:.5f},{g[1]:.5f}" if g else "",
                     "ON" if _gps_switch_on(cam) else "OFF"])
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["camera", "camera_id", "latitude", "longitude", "pin_set", "map_link", "camera_gps"])
        w.writerows(rows)
    have = sum(1 for r in rows if r[2])
    print(f"Saved {len(rows)} camera(s) to {out.resolve()}  ({have} with a pin, {len(rows) - have} without)")
    print("Edit latitude/longitude (leave blank to skip a camera), then: "
          f"python reveal.py location import \"{out}\"")


def _read_pins_file(path: str) -> list[tuple[str, str | None, str | None, str | None]]:
    """(camera, lat, lon, at) rows. With a header, columns are found by name
    (camera_id preferred over camera; extra columns ignored). Without one:
    camera,latitude,longitude or camera,"lat, lon". Blank coordinates = skip."""
    with open(Path(path).expanduser(), newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(ln for ln in f if ln.strip() and not ln.lstrip().startswith("#"))]
    if not rows:
        return []
    head = [h.strip().lower() for h in rows[0]]
    def col(*names):
        return next((head.index(n) for n in names if n in head), None)
    ci, ii = col("camera", "camera_name", "name"), col("camera_id", "id")
    la, lo, at = col("latitude", "lat"), col("longitude", "lon", "lng", "long"), col("coordinates", "at", "location")
    out = []
    if ci is not None or ii is not None:
        for r in rows[1:]:
            g = lambda i: r[i].strip() if i is not None and i < len(r) else ""
            cam = g(ii) or g(ci)
            lat, lon, both = g(la), g(lo), g(at)
            if not cam or not ((lat and lon) or both):
                continue  # no camera, or no coordinates = leave this camera alone
            out.append((cam, lat or None, lon or None, both if not (lat and lon) else None))
        return out
    for r in rows:
        r = [x.strip() for x in r]
        if len(r) >= 3 and r[1] and r[2]:
            out.append((r[0], r[1], r[2], None))
        elif len(r) == 2 and r[1]:
            out.append((r[0], None, None, r[1]))
    return out


def cmd_location_import(a):
    a.camera, a.lat, a.lon, a.at = None, None, None, None
    cmd_location_set(a)


def cmd_location_set(a):
    cl = Client()
    Client.client = "ios"
    wanted = []  # (camera text, lat, lon)
    if a.file:
        wanted += _read_pins_file(a.file)
        if not wanted:
            print(f"No camera rows with coordinates in {a.file}.")
            return
    if a.camera:
        if len(a.camera) != 1:
            sys.exit("Give one --camera with --lat/--lon (use --file for several).")
        wanted.append((a.camera[0], a.lat, a.lon, a.at))
    if not wanted:
        sys.exit('Say what to set: --camera NAME --at "45.12345, -90.12345" (or --lat/--lon), or --file pins.csv')

    plan, problems = [], []
    for cam_txt, lat, lon, at in wanted:
        try:
            la, lo = _parse_coords(lat, lon, at)
        except ValueError as e:
            problems.append(f"{cam_txt}: {e}")
            continue
        try:
            c = resolve_cameras(cl, [cam_txt])[0]
        except SystemExit as e:
            problems.append(f"{cam_txt}: {e}")
            continue
        cid = str(c.get("cameraId"))
        cam = cl.get(f"cameras/{cid}")
        cam = cam.get("response", cam)
        plan.append((cid, cam_name(cam), _gps_of(cam), (la, lo), _gps_switch_on(cam)))
    if problems:
        print("Can't set:")
        for p in problems:
            print("  " + p)
        sys.exit(1)

    same = [x for x in plan if x[2] and abs(x[2][0] - x[3][0]) < 1e-5 and abs(x[2][1] - x[3][1]) < 1e-5]
    for x in same:
        print(f"  {x[1]}: already at {x[3][0]:.5f}, {x[3][1]:.5f}; skipping")
    plan = [x for x in plan if x not in same]
    if not plan:
        print("Nothing to change.")
        return

    # For cameras with no pin yet, sanity-check against your other cameras' pins.
    others = []
    if any(not x[2] for x in plan):
        for c in cl.cameras():
            cid = str(c.get("cameraId"))
            g = _gps_of(c)
            if g is None:
                r = cl.get(f"cameras/{cid}")
                g = _gps_of(r.get("response", r))
            if g:
                others.append((cid, g[:2]))

    print("Map pins to set:")
    far = []
    for cid, name, old, new, gps_on in plan:
        if old:
            d = _miles(old[:2], new)
            print(f"  {name:22} {old[0]:.5f}, {old[1]:.5f}  ->  {new[0]:.5f}, {new[1]:.5f}   (moves {d:.2f} mi)")
            if d > 25:
                far.append(name)
        else:
            near = [(_miles(g, new)) for oc, g in others if oc != cid]
            extra = f"   ({min(near):.1f} mi from your nearest other camera)" if near else ""
            print(f"  {name:22} (none)  ->  {new[0]:.5f}, {new[1]:.5f}{extra}")
            if near and min(near) > 25:
                far.append(name)
        if gps_on:
            print(f"  {'':22} note: this camera's own GPS is ON and may replace a manual pin")
    if far and not a.force:
        sys.exit(f"\n{', '.join(far)} would be more than 25 miles from where it or your other cameras are - check the coordinates "
                 "(latitude first, minus sign on longitude). Re-run with --force if it's right.")
    confirm("\nSave these pins?", a.yes)

    for cid, name, old, new, _ in plan:
        body = {"gps": {"latitude": f"{new[0]:.5f}", "longitude": f"{new[1]:.5f}"}}
        res = cl.request("POST", f"cameras/{cid}", body=body)
        got = _gps_of((res.get("response") or {}) if isinstance(res, dict) else {})
        ok = got is not None and abs(got[0] - new[0]) < 1e-5 and abs(got[1] - new[1]) < 1e-5
        print(f"  {name}: {'saved' if ok else 'server did not confirm - check with location show'}")


def cmd_raw(a):
    params = dict(kv.split("=", 1) for kv in a.param)
    body = json.loads(a.data) if a.data else None
    method = a.method.upper()
    if method != "GET":
        confirm(f"{method} {API}/{a.path.lstrip('/')}\nbody: {json.dumps(body)}", a.yes)
    print(json.dumps(Client().request(method, a.path, params, body), indent=2))


def cmd_motion(a):
    cl = Client()
    cams = resolve_cameras(cl, a.camera)
    ids = [str(c.get("cameraId") or c.get("id")) for c in cams]
    names = ", ".join(cam_name(c) for c in cams)
    confirm(f"Turn motion detection {a.state.upper()} on {len(ids)} camera(s): {names}", a.yes)
    res = cl.request("PUT", f"settings/motion-detection/{a.state}", body={"cameraIds": ids})
    print(json.dumps(res, indent=2))
    print("Sent. Cameras pick up the change at their next check-in.")


def cmd_rename(a):
    cl = Client()
    cam = resolve_cameras(cl, [a.camera_id])[0]
    # Use whichever key the API itself uses for the camera's name.
    key = next((k for k in ("name", "cameraName", "displayName", "nickname", "label") if k in cam), "name")
    confirm(f"Rename camera {a.camera_id}: '{cam_name(cam)}' -> '{a.new_name}'  (field: {key})", a.yes)
    res = cl.request("PUT", "cameras/v2/batchUpdate",
                     body={"cameras": [{"cameraId": a.camera_id, key: a.new_name}]})
    print(json.dumps(res, indent=2))


def cmd_snap(a):
    cl = Client()
    cam = resolve_cameras(cl, [a.camera_id])[0]
    confirm(f"Request an on-demand photo from '{cam_name(cam)}' ({a.camera_id}). "
            "This may use on-demand credits on your plan.", a.yes)
    print(json.dumps(cl.request("POST", f"cameras/{a.camera_id}/photo-request"), indent=2))
    print("Requested. The photo appears after the camera's next connection.")


def cmd_download(a):
    cl = Client()
    start = local_day(a.date_from) if a.date_from else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = local_day(a.date_to, end=True) if a.date_to else datetime.now().astimezone() + timedelta(days=1)
    # Layout: <base>/<pull date-time>/<camera name>/<photo>.jpg
    base = Path(a.out)
    if a.resume:
        pulls = sorted(p for p in base.glob("????-??-??_??????") if p.is_dir()) if base.exists() else []
        if not pulls:
            sys.exit(f"Nothing to resume in {base.resolve()}.")
        out = pulls[-1]
        print(f"Resuming into {out}")
    else:
        out = base / datetime.now().strftime("%Y-%m-%d_%H%M%S")

    # --new: only photos uploaded since the last --new run into this --out folder.
    state = load_state(base) if a.new else {}
    seen_ids = set(state.get("recent_ids", {}))
    cutoff_ms = state.get("last_uploaded_ms")
    floor_ms = cutoff_ms - OVERLAP_MS if cutoff_ms else None
    lock = None
    if a.new:
        if cutoff_ms:
            print(f"New photos since last run: uploaded after "
                  f"{datetime.fromtimestamp(cutoff_ms / 1000).astimezone():%Y-%m-%d %H:%M %Z}")
        else:
            print("First --new run: no previous run recorded for this folder"
                  + (f", so starting from {a.date_from}." if a.date_from else ", so this pulls EVERYTHING."))
        base.mkdir(parents=True, exist_ok=True)
        lock = open(base / ".reveal.lock", "w")
        try:
            try:
                import fcntl  # macOS / Linux
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except ImportError:
                import msvcrt  # Windows
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            sys.exit("Another download into this folder is already running.")

    cams = cl.cameras()
    names = {str(c.get("cameraId") or c.get("id")): cam_name(c) for c in cams}
    cam_filter = ",".join(a.camera) if a.camera else None
    print(f"Range: {(f'{start:%Y-%m-%d %H:%M %Z}' if a.date_from else 'all time')} -> {end:%Y-%m-%d %H:%M %Z}"
          f"  | cameras: {cam_filter or f'all ({len(cams)})'}")

    todo: list[tuple[str, Path, dict, datetime]] = []
    scanned = 0
    for page in cl.photos(cam_filter, hd_only=a.hd_only):
        scanned += len(page)
        times = [photo_time(p) for p in page]
        if scanned == len(page) and page and (not any(times) or not any(photo_url(p) for p in page)):
            print("\nCouldn't find a timestamp or download link in the photo records.")
            print("Here is one record (links shortened) - paste this to get the script fixed:\n")
            print(json.dumps(redact_sample(page[0]), indent=2))
            return
        ups = [uploaded_ms(p) for p in page]
        for p, t, up in zip(page, times, ups):
            if t is None or not (start <= t < end):
                continue
            if a.new and floor_ms is not None:
                if up is not None and up < floor_ms:
                    continue
                if str(p.get("photoId")) in seen_ids:
                    continue
            url = photo_url(p, prefer_hd=not a.standard)
            if not url:
                continue
            cid = str(p.get("cameraId", "unknown"))
            folder = out / safe(names.get(cid) or p.get("cameraName") or cid)
            pid = str(p.get("filename") or p.get("photoId") or p.get("id") or int(t.timestamp()))
            pid = os.path.splitext(pid)[0] if pid.lower().endswith((".jpg", ".jpeg", ".png")) else pid
            ext = os.path.splitext(url.split("?")[0])[1] or ".jpg"
            dest = folder / safe(f"{t.astimezone():%Y-%m-%d_%H%M%S}_{pid}{ext}")
            todo.append((url, dest, p, t))
        print(f"\r  scanned {scanned} photos, {len(todo)} in range", end="", flush=True)
        # Results come newest-first; once a whole page is older than the
        # start date there is nothing left to find. (Only stop early if the
        # page really is newest-first, so an ascending API can't cut us short.)
        known = [t for t in times if t]
        if known and known[0] >= known[-1] and all(t < start for t in known):
            break
        # Incremental: the list is newest-upload-first, so once a whole page was
        # uploaded before the last run's cutoff (minus overlap) we're done.
        kup = [u for u in ups if u]
        if a.new and floor_ms is not None and kup and kup[0] >= kup[-1] and all(u < floor_ms for u in kup):
            break
        if a.limit and len(todo) >= a.limit:
            todo = todo[: a.limit]
            break
    print()

    if a.dry_run:
        for _, dest, _, _ in todo:
            print(dest)
        print(f"{len(todo)} photo(s) would be downloaded.")
        return

    if not todo:
        print("No new photos." if a.new else "No photos matched.")
        return
    out.mkdir(parents=True, exist_ok=True)

    def fetch(item):
        url, dest, _, _ = item
        if dest.exists() and dest.stat().st_size > 0:
            return "skip"
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        for attempt in range(3):
            try:
                with requests.get(url, stream=True, timeout=120) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 16):
                            f.write(chunk)
                tmp.replace(dest)
                return "ok"
            except requests.RequestException:
                time.sleep(2 ** attempt)
        return "fail"

    counts = {"ok": 0, "skip": 0, "fail": 0}
    fresh = []
    with cf.ThreadPoolExecutor(max_workers=a.workers) as ex:
        for i, (item, res) in enumerate(zip(todo, ex.map(fetch, todo)), 1):
            counts[res] += 1
            if res == "ok":
                fresh.append(item)
            print(f"\r  {i}/{len(todo)}  new {counts['ok']}  skipped {counts['skip']}  failed {counts['fail']}",
                  end="", flush=True)
    print()

    manifest = out / "manifest.csv"
    new = not manifest.exists()
    with open(manifest, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["file", "camera_id", "camera_name", "taken_local", "photo_id", "metadata"])
        for _, dest, p, t in fresh:
            if dest.exists():
                cid = str(p.get("cameraId", ""))
                w.writerow([dest.relative_to(out), cid, names.get(cid, ""), t.astimezone().isoformat(),
                            p.get("photoId", ""), json.dumps(p.get("metadata", ""))])
    print(f"Done. Files in {out.resolve()}  (manifest: {manifest.name})")

    if a.new and not a.limit:
        # Remember what we got. Only move the cutoff forward if everything
        # succeeded, so failed photos are retried next run; the id list stops
        # the overlap window from downloading anything twice.
        got = {str(p.get("photoId")): uploaded_ms(p) or 0 for _, d, p, _ in todo if d.exists()}
        recent = dict(state.get("recent_ids", {}))
        recent.update(got)
        new_cut = cutoff_ms or 0
        if not counts["fail"]:
            new_cut = max([new_cut] + [u for u in got.values() if u])
        keep_after = new_cut - 2 * OVERLAP_MS
        recent = {k: v for k, v in recent.items() if v >= keep_after}
        save_state(base, {"last_uploaded_ms": new_cut or None, "recent_ids": recent,
                          "last_run": datetime.now().astimezone().isoformat(),
                          "last_run_folder": out.name, "last_run_new": counts["ok"]})

    if counts["fail"]:
        print("Some downloads failed; they'll be retried on the next --new run "
              "(or re-run with --resume to retry now).")
        sys.exit(2)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="reveal", description="Unofficial Tactacam Reveal CLI")
    ap.add_argument("--client", choices=["web", "ios"], default="web",
                    help="identify as the web portal (default) or the iOS app")
    ap.add_argument("--ua", help=f"mobile user-agent string for --client ios (default {MOBILE_UA})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login", help="sign in and store tokens")
    p.add_argument("--email")
    p.set_defaults(fn=cmd_login)

    sub.add_parser("logout", help="delete stored tokens").set_defaults(fn=cmd_logout)

    p = sub.add_parser("cameras", help="list cameras")
    p.add_argument("--json", action="store_true", help="print the raw API response")
    p.set_defaults(fn=cmd_cameras)

    p = sub.add_parser("download", help="download photos (all, or a date range)")
    p.add_argument("--from", dest="date_from", metavar="YYYY-MM-DD", help="inclusive; default: no limit (all photos)")
    p.add_argument("--to", dest="date_to", metavar="YYYY-MM-DD", help="inclusive; default today")
    p.add_argument("--camera", action="append", metavar="ID", help="limit to camera id (repeatable)")
    p.add_argument("--out", default="reveal-photos",
                   help="base folder; each pull goes in a <date-time> subfolder (default ./reveal-photos)")
    p.add_argument("--new", action="store_true",
                   help="only photos uploaded since the last --new run into this --out folder (for daily jobs)")
    p.add_argument("--resume", action="store_true",
                   help="continue into the most recent pull folder instead of starting a new one")
    p.add_argument("--hd-only", action="store_true", help="only photos that have an HD version")
    p.add_argument("--standard", action="store_true", help="prefer standard-res URL over HD")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--limit", type=int, help="stop after N photos (for testing)")
    p.add_argument("--dry-run", action="store_true", help="list what would be downloaded")
    p.set_defaults(fn=cmd_download)

    p = sub.add_parser("motion", help="turn motion detection on/off")
    p.add_argument("state", choices=["on", "off"])
    p.add_argument("--camera", action="append", metavar="ID", help="camera id (repeatable); default all")
    p.add_argument("-y", "--yes", action="store_true", help="skip the confirmation prompt")
    p.set_defaults(fn=cmd_motion)

    p = sub.add_parser("rename", help="rename a camera")
    p.add_argument("camera_id")
    p.add_argument("new_name")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(fn=cmd_rename)

    p = sub.add_parser("snap", help="request an on-demand photo")
    p.add_argument("camera_id")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(fn=cmd_snap)

    p = sub.add_parser("delete", help="delete photos from the Reveal cloud (preview unless --yes-delete)")
    p.add_argument("--from", dest="date_from", metavar="YYYY-MM-DD", help="photos taken on or after this day")
    p.add_argument("--to", dest="date_to", metavar="YYYY-MM-DD", help="photos taken on or before this day")
    p.add_argument("--older-than", type=int, metavar="DAYS", help="photos taken more than DAYS days ago")
    p.add_argument("--camera", action="append", metavar="ID or NAME", help="limit to cameras (repeatable)")
    p.add_argument("--only-downloaded", metavar="FOLDER",
                   help="only delete photos already saved under FOLDER (e.g. your Reveal_Pictures folder)")
    p.add_argument("--limit", type=int, help="at most N photos (use 1 for a first test)")
    p.add_argument("--report", nargs="?", const="", metavar="CSV",
                   help="write the full list of photos to a CSV (default name: reveal-delete-preview_<time>.csv)")
    p.add_argument("--yes-delete", action="store_true", help="actually delete (otherwise preview only)")
    p.add_argument("--confirm-count", type=int, metavar="N",
                   help="for unattended runs: delete only if exactly N photos match (skips typing)")
    p.set_defaults(fn=cmd_delete)

    p = sub.add_parser("hd", help="request and download full-resolution (HD) photos")
    hsub = p.add_subparsers(dest="hd_cmd", required=True)
    for nm, fn, hlp in (("request", cmd_hd_request, "ask cameras to upload HD originals"),
                        ("download", cmd_hd_download, "download HD photos that have arrived")):
        q = hsub.add_parser(nm, help=hlp)
        q.add_argument("--from", dest="date_from", metavar="YYYY-MM-DD", help="photos taken on or after this day")
        q.add_argument("--to", dest="date_to", metavar="YYYY-MM-DD", help="photos taken on or before this day")
        q.add_argument("--camera", action="append", metavar="ID or NAME", help="limit to cameras (repeatable)")
        q.add_argument("--photo-id", action="append", metavar="ID",
                       help="a photo: the full photo ID from manifest.csv, or the camera file number "
                            "(e.g. W1000521) together with exactly one --camera (repeatable)")
        q.add_argument("--limit", type=int, help="at most N photos (newest first)")
        q.set_defaults(fn=fn)
        if nm == "request":
            q.add_argument("--ids-file", metavar="CSV",
                           help="request a list: CSV with camera and photo_id columns (one photo per line)")
            q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
        else:
            q.add_argument("--out", default="reveal-photos",
                           help="base folder; HD photos go in <base>/HD/<camera>/ with the same file name "
                                "as the original (default ./reveal-photos)")
            q.add_argument("--again", action="store_true", help="re-download HD photos already downloaded")
            q.add_argument("--dry-run", action="store_true", help="list what would be downloaded")

    p = sub.add_parser("location", help="show or set cameras' map pins (GPS location)")
    lsub = p.add_subparsers(dest="loc_cmd", required=True)
    q = lsub.add_parser("show", help="list each camera's map pin")
    q.add_argument("--camera", action="append", metavar="ID or NAME", help="camera (repeatable); default all")
    q.add_argument("--links", action="store_true", help="add a Google Maps link for each pin")
    q.set_defaults(fn=cmd_location_show)
    q = lsub.add_parser("set", help='set a map pin, e.g. --camera "North Ridge" --at "45.12345, -90.12345"')
    q.add_argument("--camera", action="append", metavar="ID or NAME", help="the camera to set")
    q.add_argument("--at", metavar='"LAT, LON"', help='coordinates as copied from Google Maps, e.g. "45.12345, -90.12345"')
    q.add_argument("--lat", metavar="LATITUDE")
    q.add_argument("--lon", metavar="LONGITUDE")
    q.add_argument("--file", metavar="CSV", help="several cameras: CSV with camera,latitude,longitude per line")
    q.add_argument("--force", action="store_true",
                   help="allow a pin more than 25 miles from its old spot or your other cameras")
    q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
    q.set_defaults(fn=cmd_location_set)
    q = lsub.add_parser("export", help="save every camera's map pin to an editable CSV")
    q.add_argument("--out", default="camera-pins.csv", metavar="CSV", help="file to write (default camera-pins.csv)")
    q.add_argument("--camera", action="append", metavar="ID or NAME", help="camera (repeatable); default all")
    q.set_defaults(fn=cmd_location_export)
    q = lsub.add_parser("import", help="set map pins from an edited export (only rows that changed)")
    q.add_argument("file", metavar="CSV")
    q.add_argument("--force", action="store_true",
                   help="allow a pin more than 25 miles from its old spot or your other cameras")
    q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
    q.set_defaults(fn=cmd_location_import)

    p = sub.add_parser("settings", help="show or change camera settings (as the iOS app does)")
    ssub = p.add_subparsers(dest="settings_cmd", required=True)
    q = ssub.add_parser("show", help="list each camera's settings and allowed values")
    q.add_argument("--camera", action="append", metavar="ID", help="camera id or name (repeatable); default all")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_settings_show)
    q = ssub.add_parser("set", help='change settings, e.g. set --camera ID "Flash Power=Low"')
    q.add_argument("changes", nargs="*", metavar='"Option=Value"')
    q.add_argument("--file", metavar="PATH", help="read Option=Value lines from a file (see settings export)")
    q.add_argument("--camera", action="append", metavar="ID or NAME", help="camera id or name (repeatable)")
    q.add_argument("--all", action="store_true", help="apply to every camera")
    q.add_argument("--force", action="store_true", help="allow changes that can stop photos (FTP/Motion/SD Loop OFF)")
    q.add_argument("-y", "--yes", action="store_true")
    q.set_defaults(fn=cmd_settings_set)
    q = ssub.add_parser("export", help="save a camera's settings to an editable file")
    q.add_argument("--camera", required=True, metavar="ID or NAME")
    q.add_argument("--out", metavar="PATH", help="file to write (default: print)")
    q.set_defaults(fn=cmd_settings_export)

    p = sub.add_parser("inspect", help="show sample photo records and how they're parsed")
    p.add_argument("--size", type=int, default=3)
    p.add_argument("--camera", action="append", metavar="ID")
    p.set_defaults(fn=cmd_inspect)

    p = sub.add_parser("raw", help="call any API path, e.g. raw photos/v2 size=5")
    p.add_argument("path")
    p.add_argument("param", nargs="*", metavar="key=value", help="query parameters")
    p.add_argument("-X", "--method", default="GET")
    p.add_argument("-d", "--data", help="JSON body for PUT/POST/PATCH")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(fn=cmd_raw)

    a = ap.parse_args(argv)
    Client.client = a.client
    if a.ua:
        Client.mobile_ua = a.ua
    try:
        a.fn(a)
    except requests.HTTPError as e:
        sys.exit(f"API error: {e.response.status_code} {e.response.text[:300]}")
    except KeyboardInterrupt:
        sys.exit("\nInterrupted. Re-run with --resume to finish this pull; completed files are skipped.")


if __name__ == "__main__":
    main()
