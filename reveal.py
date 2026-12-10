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

__version__ = "0.4.2"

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

    def photos(self, camera_ids: str | None = None, hd_only: bool = False, **extra):
        """Yield pages (lists of photo dicts) from photos/v2, following nextToken.
        extra: more query parameters, e.g. tagIds, excludePhotosWithTags,
        includeWeatherData, photoGroupId."""
        key, seen_keys, seen_first = None, set(), set()
        while True:
            data = self.get("photos/v2", {
                "size": PAGE_SIZE,
                "cameraIds": camera_ids,
                "hdPhotos": "true" if hd_only else None,
                "paginationKey": key,
                **extra,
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


TIME_KEYS = ("photoDateUtc", "photoTimestamp", "videoTimestamp", "photoDateTime", "dateTaken", "takenAt", "captureTime", "capturedTimestamp",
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


DATE_HELP = "YYYY-MM-DD, today, yesterday, or days/weeks ago like 7d or 2w"


def local_day(s: str, end: bool = False) -> datetime:
    """Start of a day in local time (or the start of the next day when end=True).
    Accepts YYYY-MM-DD, 'today', 'yesterday', and relative days/weeks: 7d, 2w, '3 days'."""
    from datetime import date
    v = str(s).strip().lower()
    today = date.today()
    m = re.fullmatch(r"(\d+)\s*(d|day|days|w|wk|week|weeks)(\s*ago)?", v)
    if v == "today":
        day = today
    elif v == "yesterday":
        day = today - timedelta(days=1)
    elif v in ("last-week", "lastweek", "last week"):
        day = today - timedelta(days=7)
    elif m:
        n = int(m.group(1))
        day = today - timedelta(days=n * (7 if m.group(2).startswith("w") else 1))
    else:
        try:
            day = datetime.strptime(v.replace("/", "-"), "%Y-%m-%d").date()
        except ValueError:
            sys.exit(f"Can't read the date '{s}'. Use {DATE_HELP}.")
    if end:
        day = day + timedelta(days=1)
    return datetime(day.year, day.month, day.day).astimezone()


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
        cur = str(item.get("code", "")).rstrip("#")
        choices.append("a value like " + (cur if cur not in ("", "null", "OFF", "ON") else "HH:MM"))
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
             "#   reveal settings set --file THIS_FILE --all",
             "# Lines starting with # are ignored. Allowed values are listed after each setting.", ""]
    for it in items:
        if it.get("option") == "Reserved settings":
            continue
        choices = " | ".join(str(o.get("key")) for o in it.get("options", []))
        val = _display(it)
        if val.lower() in ("", "null", "none"):  # not set on this camera: leave it out, but show how to set it
            lines.append(f"# {it['option']}=".ljust(40) + f"  # not set on this camera; {choices}")
            continue
        lines.append(f"{it['option']}={val}".ljust(40) + f"  # {choices}")
    text = "\n".join(lines) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"Saved {a.out}")
    else:
        print(text, end="")


def cmd_settings_compare(a):
    """Show which settings differ between cameras."""
    cl = Client()
    Client.client = "ios"
    cams = resolve_cameras(cl, a.camera)
    if len(cams) < 2:
        sys.exit("Pick at least two cameras (or leave out --camera to compare all).")
    order, grid, names = [], {}, []
    for c in cams:
        cid = str(c.get("cameraId"))
        items = c.get("settings") if isinstance(c.get("settings"), list) else None
        cam = c
        if items is None:
            cam, items = get_settings(cl, cid)
        name = cam_name(cam) or cam_name(c)
        names.append(name)
        for it in items:
            opt = it.get("option")
            if not opt or opt == "Reserved settings":
                continue
            if opt not in grid:
                order.append(opt)
                grid[opt] = {}
            grid[opt][name] = _display(it)
    differ = [o for o in order if len({grid[o].get(n, "(n/a)") for n in names}) > 1]
    same = [o for o in order if o not in differ]
    if a.csv:
        with open(Path(a.csv).expanduser(), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["setting"] + names)
            for o in order:
                w.writerow([o] + [grid[o].get(n, "") for n in names])
        print(f"Wrote all {len(order)} settings x {len(names)} cameras to {a.csv}")
    if not differ:
        print(f"All {len(names)} cameras have the same values for all {len(order)} settings.")
    for o in differ:
        print(f"\n{o}")
        groups: dict[str, list[str]] = {}
        for n in names:
            groups.setdefault(grid[o].get(n, "(not on this camera)"), []).append(n)
        for val, who in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            print(f"  {val:18} {', '.join(who)}")
    if a.all and same:
        print("\nSame on every camera:")
        for o in same:
            print(f"  {o:22} {grid[o].get(names[0], '')}")
    elif same and differ:
        print(f"\n{len(same)} other setting(s) are the same on every camera (show them with --all).")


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
        if v.strip().lower() in ("", "null", "none"):
            print(f"Skipping {k.strip()}: no value given (left as it is on each camera).")
            continue
        pairs.append((k.strip(), v.strip()))
    if not pairs:
        sys.exit("Nothing to change: every line in the file was empty or 'null'.")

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

    def one_by_one(batch, lf):
        nonlocal ok, fail
        for pid, p, t in batch:
            try:
                res = cl.request("DELETE", f"photos/{requests.utils.quote(pid, safe='')}")
                good = not isinstance(res, dict) or res.get("messageCode", "Success") in ("Success", None) \
                    or res.get("status") in (200, 204)
            except requests.HTTPError as e:
                good, res = False, {"error": e.response.status_code}
            log_line(lf, pid, p, t, good, res)

    def log_line(lf, pid, p, t, good, res=None):
        nonlocal ok, fail
        now = datetime.now().astimezone().isoformat()
        if good:
            ok += 1
            lf.write(f"{now}\tdeleted\t{pid}\t{t.astimezone().isoformat()}\t{names.get(str(p.get('cameraId')), '')}\n")
        else:
            fail += 1
            lf.write(f"{now}\tFAILED\t{pid}\t{json.dumps(res)[:200]}\n")

    with open(log, "a", encoding="utf-8") as lf:
        # Reveal's batch delete (DELETE photos/batchDelete {"photoIds": [...]}) takes many photos
        # per request. If a batch is refused, fall back to deleting that batch one photo at a time.
        batch_ok = not a.one_at_a_time
        for i in range(0, len(targets), HD_BATCH):
            batch = targets[i:i + HD_BATCH]
            if batch_ok:
                try:
                    res = cl.request("DELETE", "photos/batchDelete", body={"photoIds": [pid for pid, _, _ in batch]})
                    r = res if isinstance(res, dict) else {}
                    inner = r.get("response") if isinstance(r.get("response"), dict) else {}
                    good = r.get("success", inner.get("success", True)) is not False and \
                        r.get("messageCode", "Success") in ("Success", None)
                except requests.HTTPError as e:
                    good, res = False, {"error": e.response.status_code}
                if good:
                    for pid, p, t in batch:
                        log_line(lf, pid, p, t, True)
                else:
                    batch_ok = False  # don't retry batches; finish one at a time
                    print(f"\n  Batch delete not accepted ({json.dumps(res)[:120]}); deleting one at a time.")
                    one_by_one(batch, lf)
            else:
                one_by_one(batch, lf)
            print(f"\r  {min(i + HD_BATCH, len(targets))}/{len(targets)}  deleted {ok}  failed {fail}",
                  end="", flush=True)
    print(f"\nDone. Log: {log}")
    if fail:
        sys.exit(2)


# ------------------------------------------------------------------- HD ----
# HD originals live on the camera's SD card. POST /photos/batchHdPhotoRequest
# asks the cameras to upload them at their next check-in; after that the photo
# record shows hdPhoto: true and appears in the hdPhotos=true list.
HD_BATCH = 25
HD_STATE = ".reveal-hd-state.json"


def select_photos(cl, a, hd_list=False, extra=None):
    """Photos matching --from/--to/--camera/--photo-id/--tag/--limit, newest first."""
    start = local_day(a.date_from) if a.date_from else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = local_day(a.date_to, end=True) if a.date_to else datetime.now().astimezone() + timedelta(days=1)
    cams = resolve_cameras(cl, a.camera)
    names = {str(c.get("cameraId")): cam_name(c) for c in cams}
    want_ids = set(getattr(a, "photo_id", None) or [])
    params = dict(tag_params(cl, a))
    params.update(extra or {})
    out, scanned = [], 0
    for page in cl.photos(",".join(names) if a.camera else None, hd_only=hd_list, **params):
        scanned += len(page)
        times = [photo_time(p) for p in page]
        for p, t in zip(page, times):
            if t is None or not (start <= t < end) or str(p.get("cameraId")) not in names:
                continue
            if want_ids and str(p.get("photoId")) not in want_ids and str(p.get("filename")) not in want_ids:
                continue
            out.append((p, t))
        print(f"\r  scanned {scanned} photos, {min(len(out), a.limit) if a.limit else len(out)} match",
              end="", flush=True)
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
    if getattr(a, "exif", False):
        done = [(d, p, t) for _, d, p, t in todo if d.exists() and str(p.get("photoId")) in got]
        if done:
            print(f"Wrote EXIF to {stamp_exif(cl, done, names)} HD photo(s).")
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
    params = dict(tag_params(cl, a))
    if a.with_weather:
        params["includeWeatherData"] = "true"
    for page in cl.photos(cam_filter, hd_only=a.hd_only, **params):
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
    rows = []
    for _, dest, p, t in fresh:
        if dest.exists():
            cid = str(p.get("cameraId", ""))
            row = {"file": str(dest.relative_to(out)), "camera_id": cid, "camera_name": names.get(cid, ""),
                   "taken_local": t.astimezone().isoformat(), "photo_id": p.get("photoId", ""),
                   "metadata": json.dumps(p.get("metadata", ""))}
            if a.with_weather:
                row.update(photo_meta(p, names, tag_names=None, weather_only=True))
            rows.append(row)
    cols = MANIFEST_COLS + (WEATHER_COLS if a.with_weather else [])
    append_csv(manifest, cols, rows)
    if a.exif and fresh:
        n = stamp_exif(cl, [(dest, p, t) for _, dest, p, t in fresh if dest.exists()], names)
        print(f"Wrote EXIF to {n} photo(s).")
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


# ------------------------------------------------------------------- usage ----
def plan_allowance(cl, cams) -> list:
    """The account's shared photo allowance per plan tier, as the app's Plan screen shows it:
    used / (quota + extra), resetting at the billing cycle end. Only these fields are read
    from the account record, which also holds personal details."""
    try:
        res = cl.get("account")
    except requests.HTTPError:
        return []
    acct = res.get("response", res) if isinstance(res, dict) else {}
    sub = acct.get("subscription") if isinstance(acct.get("subscription"), dict) else acct
    usage = sub.get("photoUsage") if isinstance(sub.get("photoUsage"), dict) else {}
    quota = sub.get("photoQuota") if isinstance(sub.get("photoQuota"), dict) else {}
    plans = {}
    for c in cams:
        if c.get("planTier"):
            key = (str(c["planTier"]), str(c.get("billingCycle") or "month"))
            plans[key] = plans.get(key, 0) + 1
    out = []
    for (tier, cycle), n in sorted(plans.items()):
        info = sub.get("yearlySubInfo" if cycle.startswith("year") else "monthlySubInfo") or {}
        end = info.get("cycleEndTime") if isinstance(info, dict) else None
        reset = datetime.fromtimestamp(float(end)).astimezone() if isinstance(end, (int, float)) else None
        unlimited = tier.lower() == "pro" or quota.get(tier) == -1
        base = quota.get(tier)
        extra = quota.get(f"{tier}Overage") or 0
        allowance = None if unlimited or base is None else int(base) + int(extra or 0)
        out.append({"plan": tier, "billing": cycle, "cameras": n, "used": usage.get(tier),
                    "allowance": "unlimited" if unlimited else allowance, "included": base, "extra": extra,
                    "resets": reset.isoformat() if reset else None})
    return out


def cycle_start(resets: str, billing: str):
    """Start of the billing cycle that ends at `resets`: one month (or year) earlier."""
    r = parse_ts(resets)
    if str(billing).startswith("year"):
        y, m = r.year - 1, r.month
    else:
        y, m = (r.year, r.month - 1) if r.month > 1 else (r.year - 1, 12)
    for day in (r.day, 30, 29, 28):
        try:
            return r.replace(year=y, month=m, day=day)
        except ValueError:
            continue


def cmd_usage(a):
    """Plan allowance, plus per-camera photo counts the tool works out itself (this cycle and recent days)."""
    cl = Client()
    Client.client = "ios"
    cams = resolve_cameras(cl, a.camera)
    names = {str(c.get("cameraId")): cam_name(c) for c in cams}
    plans = plan_allowance(cl, cl.cameras() if a.camera else cams)
    plan_of = {(str(pl["plan"]), str(pl["billing"])): pl for pl in plans}
    starts = {k: cycle_start(pl["resets"], pl["billing"]) for k, pl in plan_of.items() if pl["resets"]}
    for k, pl in plan_of.items():
        pl["renewed"] = starts[k].isoformat() if k in starts else None
    windows = [1, 7, 30] if a.days is None else sorted({1, 7, a.days})
    now = datetime.now().astimezone()
    since = min([now - timedelta(days=max(windows))] + list(starts.values()))
    cam_start = {}
    for c in cams:
        key = (str(c.get("planTier")), str(c.get("billingCycle") or "month"))
        cam_start[str(c.get("cameraId"))] = starts.get(key)
    counts = {cid: {w: 0 for w in windows} for cid in names}
    cycle = {cid: 0 for cid in names}
    scanned = 0
    for page in cl.photos(",".join(names) if a.camera else None):
        scanned += len(page)
        ups = []
        for p in page:
            up = uploaded_ms(p)
            ups.append(up)
            cid = str(p.get("cameraId"))
            if up is None or cid not in counts or str(p.get("photoType", "")).lower() == "hdphoto":
                continue
            age_days = (now.timestamp() * 1000 - up) / 86400000
            for w in windows:
                if age_days <= w:
                    counts[cid][w] += 1
            st = cam_start.get(cid)
            if st is not None and up >= st.timestamp() * 1000:
                cycle[cid] += 1
        print(f"\r  counted {scanned} photos", end="", flush=True, file=sys.stderr)
        known = [u for u in ups if u]
        if known and known[0] >= known[-1] and known[-1] < since.timestamp() * 1000:
            break
    print(file=sys.stderr)
    rows = []
    for c in cams:
        cid = str(c.get("cameraId"))
        u = c.get("usage") if isinstance(c.get("usage"), dict) else {}
        pl = plan_of.get((str(c.get("planTier")), str(c.get("billingCycle") or "month")))
        allow = pl["allowance"] if pl and isinstance(pl["allowance"], int) else None
        n = cycle[cid] if cam_start.get(cid) is not None else None
        rows.append({"camera": names[cid], "camera_id": cid, "plan": c.get("planTier"),
                     "billing": c.get("billingCycle"),
                     "uploaded_this_cycle": n,
                     "pct_of_plan": round(n * 100 / allow, 1) if n is not None and allow else None,
                     "reveal_photos": u.get("photos"), "reveal_stored_photos": u.get("storedPhotos"),
                     **{f"uploaded_last_{w}d": counts[cid][w] for w in windows}})
    if a.json:
        print(json.dumps({"plans": plans, "cameras": rows}, indent=2))
        return
    for pl in plans:
        used, allow = pl["used"], pl["allowance"]
        line = f"{str(pl['plan']).title()} plan ({pl['billing']}ly, {pl['cameras']} camera(s)): "
        if allow == "unlimited":
            line += f"{used if used is not None else '?'} photos used (unlimited)"
        elif used is not None and allow:
            line += f"{used:,} of {allow:,} photos used ({used * 100 / allow:.1f}%)"
            if pl["extra"]:
                line += f" - {pl['included']:,} included + {pl['extra']:,} extra"
        else:
            line += f"{used if used is not None else '?'} of {allow if allow else '?'} photos used"
        if pl["resets"]:
            r = parse_ts(pl["resets"])
            days = max(0, (r - datetime.now().astimezone()).days)
            line += f", resets {r:%Y-%m-%d} ({days} day{'s' if days != 1 else ''})"
        print(line)
    if plans:
        print()

    def cell(v, pct=False):
        if v is None:
            return "?"
        return f"{v:.1f}%" if pct else f"{v:,}"
    head = "".join(f"{f'Last {w}d':>9}" for w in windows)
    firsts = sorted(set(starts.values()))
    since_lbl = f"Since {firsts[0]:%m-%d}" if len(firsts) == 1 else "Since renew"
    print(f"{'Camera':22} {'Plan':13} {'Billing':8} {since_lbl:>11} {'% of plan':>9}{head}")
    for r in rows:
        print(f"{r['camera'][:22]:22} {str(r['plan'] or '?'):13} {str(r['billing'] or '?'):8} "
              f"{cell(r['uploaded_this_cycle']):>11} {cell(r['pct_of_plan'], True):>9}"
              + "".join(f"{r[f'uploaded_last_{w}d']:>9}" for w in windows))
    known = [r for r in rows if r["uploaded_this_cycle"] is not None]
    tc = f"{sum(r['uploaded_this_cycle'] for r in known):,}" if known else ""
    used_keys = {(str(r["plan"]), str(r["billing"] or "month")) for r in rows if r["pct_of_plan"] is not None}
    allow_sum = sum(plan_of[k]["allowance"] for k in used_keys if isinstance(plan_of[k]["allowance"], int))
    counted = sum(r["uploaded_this_cycle"] for r in rows if r["pct_of_plan"] is not None)
    tp = counted * 100 / allow_sum if allow_sum else 0
    tot = "".join(f"{sum(r[f'uploaded_last_{w}d'] for r in rows):>9}" for w in windows)
    print(f"{'All cameras':22} {'':13} {'':8} {tc:>11} {(f'{tp:.1f}%' if known else ''):>9}{tot}")
    print("\n'Since MM-DD' counts photos uploaded since the plan last renewed; it and 'Last Nd' are photos uploaded in that period, counted by this tool from the photos "
          "still in your account. HD copies aren't counted, since they don't use the plan's allowance; photos "
          "you've deleted still do, so the plan line can be higher. '% of plan' is that count as a share of the plan's allowance. Reveal's own per-camera "
          "counter is in --json as reveal_photos.")


# ============================================================== shared helpers
MANIFEST_COLS = ["file", "camera_id", "camera_name", "taken_local", "photo_id", "metadata"]
WEATHER_COLS = ["temperature", "temp_12h_min", "temp_12h_max", "weather", "wind_direction", "wind_degrees",
                "wind_speed", "wind_gust", "pressure", "pressure_tendency", "moon_phase", "sun_phase",
                "weather_observed"]
EXPORT_COLS = ["photo_id", "filename", "camera_id", "camera_name", "taken_local", "uploaded_local", "photo_type",
               "hd_in_cloud", "video_id", "tags", "battery", "signal"] + WEATHER_COLS


def append_csv(path: Path, cols: list[str], rows: list[dict]) -> None:
    """Append rows to a CSV, keeping an existing file's columns if it already has some."""
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size:
        with open(path, newline="", encoding="utf-8") as f:
            cols = next(csv.reader(f), cols) or cols
        mode, header = "a", False
    else:
        mode, header = "w", True
    with open(path, mode, newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if header:
            w.writeheader()
        w.writerows(rows)


def photo_meta(p: dict, names: dict, tag_names: dict | None = None, weather_only: bool = False) -> dict:
    """Flatten a photo record (including its weather) into export columns.
    Values are as Reveal reports them; units are whatever the account uses."""
    wr = p.get("weatherRecord") or p.get("weatherData") or {}
    wd = wr.get("windDirection") or {}
    tr = wr.get("temperatureRange12Hours") or {}
    w = {"temperature": wr.get("temperature", ""), "temp_12h_min": tr.get("min", ""), "temp_12h_max": tr.get("max", ""),
         "weather": wr.get("weatherLabel", ""), "wind_direction": wd.get("cardinalLabel", ""),
         "wind_degrees": wd.get("degrees", ""), "wind_speed": wd.get("speed", ""), "wind_gust": wr.get("windGust", ""),
         "pressure": wr.get("barometricPressure", ""), "pressure_tendency": wr.get("pressureTendency", ""),
         "moon_phase": wr.get("moonPhase", ""), "sun_phase": wr.get("sunPhase", ""),
         "weather_observed": wr.get("observationTime", "")}
    if weather_only:
        return w
    t, up = photo_time(p), uploaded_ms(p)
    cid = str(p.get("cameraId", ""))
    md = p.get("metadata") or {}
    tags = [str((tag_names or {}).get(str(x), x)) for x in (p.get("tagIds") or [])]
    return {"photo_id": p.get("photoId", ""), "filename": p.get("filename", ""), "camera_id": cid,
            "camera_name": names.get(cid) or p.get("cameraName", ""),
            "taken_local": t.astimezone().isoformat() if t else "",
            "uploaded_local": datetime.fromtimestamp(up / 1000).astimezone().isoformat() if up else "",
            "photo_type": p.get("photoType", ""), "hd_in_cloud": "yes" if p.get("hdPhoto") else "no",
            "video_id": p.get("videoId", ""), "tags": "|".join(tags),
            "battery": md.get("batteryLevel", ""), "signal": md.get("signal", ""), **w}


# ------------------------------------------------------------------ tags ----
def get_tags(cl) -> list[dict]:
    res = cl.get("photo-tags")
    r = res.get("response", res) if isinstance(res, dict) else {}
    tags = r.get("photoTags") if isinstance(r, dict) else r
    return [t for t in (tags or []) if isinstance(t, dict)]


def resolve_tag(tags: list[dict], name: str) -> dict:
    w = name.strip().lower()
    exact = [t for t in tags if str(t.get("name", "")).lower() == w or str(t.get("tagId")) == name]
    part = exact or [t for t in tags if w in str(t.get("name", "")).lower()]
    if len(part) == 1:
        return part[0]
    names = ", ".join(sorted(str(t.get("name")) for t in tags))
    sys.exit(f"Tag '{name}' " + ("matches several tags" if part else "not found") + f". Tags: {names}")


def tag_params(cl, a) -> dict:
    """photos/v2 filters for --tag / --untagged."""
    want = getattr(a, "tag", None) or []
    if getattr(a, "untagged", False):
        if want:
            sys.exit("Use --tag or --untagged, not both.")
        return {"excludePhotosWithTags": "true"}
    if not want:
        return {}
    tags = get_tags(cl)
    return {"tagIds": ",".join(str(resolve_tag(tags, n)["tagId"]) for n in want)}


def cmd_tags(a):
    cl = Client()
    Client.client = "ios"
    tags = sorted(get_tags(cl), key=lambda t: (t.get("sortOrder", 0), str(t.get("name"))))
    if a.json:
        print(json.dumps(tags, indent=2))
        return
    for t in tags:
        print(f"  {str(t.get('name')):24} {t.get('tagId')}")
    print(f"\n{len(tags)} tag(s). Filter with --tag NAME (or --untagged) on download, export and gallery add.")


def pick_photos(cl, a, hd_list=False, extra=None):
    """Photos chosen by --photo-id/--ids-file (exact) or by --from/--to/--camera/--tag/--limit."""
    if getattr(a, "photo_id", None) or getattr(a, "ids_file", None):
        picked, names, problems = lookup_ids(cl, a)
        for pr in problems:
            print("  skipped: " + pr)
        return picked, names, problems
    if not (a.date_from or a.date_to or a.limit or getattr(a, "tag", None) or getattr(a, "untagged", False)):
        sys.exit("Say which photos: --photo-id, --ids-file, --from/--to, --tag/--untagged, or --limit N.")
    picked, names = select_photos(cl, a, hd_list=hd_list, extra=extra)
    return picked, names, []


def photo_record(cl, pid: str) -> dict:
    """The full record for one photo. Unlike the photo list, it includes tagIds."""
    r = cl.get(f"photos/{requests.utils.quote(str(pid), safe='')}", {"shouldIncludeMetaPhotos": "true"})
    rr = r.get("response", r) if isinstance(r, dict) else {}
    return rr.get("photo", rr) if isinstance(rr, dict) else {}


def cmd_tag_set(a):
    cl = Client()
    Client.client = "ios"
    tags = get_tags(cl)
    names_by_id = {str(t.get("tagId")): t.get("name") for t in tags}
    tag = None if a.clear else resolve_tag(tags, a.tag_name)
    picked, names, problems = pick_photos(cl, a)
    new = [] if a.clear else [tag["tagId"]]
    todo = []
    for p, t in picked:
        cur = list(photo_record(cl, p["photoId"]).get("tagIds") or [])  # the list view leaves tags out
        if cur != new:
            todo.append((p, t, cur))
    if not todo:
        print("Nothing to change." + (" (These photos have no tag.)" if a.clear else ""))
        sys.exit(3 if problems else 0)
    what = "remove the tag from" if a.clear else f"tag as '{tag.get('name')}'"
    print(f"{len(todo)} photo(s) to {what}:")
    for p, t, cur in todo[:10]:
        now = ", ".join(str(names_by_id.get(str(x), x)) for x in cur) or "no tag"
        print(f"  {names.get(str(p.get('cameraId')), '?'):20} {t.astimezone():%Y-%m-%d %H:%M}  "
              f"{p.get('filename')}  (now: {now})")
    if len(todo) > 10:
        print(f"  ... and {len(todo) - 10} more")
    confirm("", a.yes)
    ok = bad = 0
    for p, _, _ in todo:
        res = cl.request("PUT", f"photos/{requests.utils.quote(str(p['photoId']), safe='')}", body={"tagIds": new})
        got = (((res or {}).get("response") or {}).get("photo") or {}) if isinstance(res, dict) else {}
        after = got.get("tagIds") if "tagIds" in got else photo_record(cl, p["photoId"]).get("tagIds")
        if list(after or []) == new:
            ok += 1
        else:
            bad += 1
            print(f"\n  {p.get('filename')}: Reveal reports tags {after!r} after the change")
        print(f"\r  confirmed {ok}/{len(todo)}", end="", flush=True)
    print()
    if bad:
        print(f"{bad} photo(s) didn't end up with the expected tag.")
        sys.exit(2)
    if problems:
        sys.exit(3)


# --------------------------------------------------------------- galleries ----
def get_galleries(cl) -> list[dict]:
    res = cl.get("photoGroups", {"galleryType": "standard"})
    r = res.get("response", res) if isinstance(res, dict) else {}
    return [g for g in (r.get("photoGroups") or []) if isinstance(g, dict)]


def resolve_gallery(galleries: list[dict], name: str) -> dict:
    w = name.strip().lower()
    exact = [g for g in galleries if str(g.get("name", "")).lower() == w or str(g.get("photoGroupId")) == name]
    part = exact or [g for g in galleries if w in str(g.get("name", "")).lower()]
    if len(part) == 1:
        return part[0]
    names = ", ".join(sorted(str(g.get("name")) for g in galleries)) or "(none)"
    sys.exit(f"Gallery '{name}' " + ("matches several galleries" if part else "not found") + f". Galleries: {names}")


def gallery_member_ids(cl, gid) -> set[str]:
    ids = set()
    for page in cl.photos(None, photoGroupId=gid):
        ids.update(str(p.get("photoId")) for p in page)
    return ids


def cmd_gallery_list(a):
    cl = Client()
    Client.client = "ios"
    gs = get_galleries(cl)
    if a.json:
        print(json.dumps(gs, indent=2))
        return
    for g in sorted(gs, key=lambda g: str(g.get("name")).lower()):
        print(f"  {str(g.get('name')):28} {str(g.get('count', '?')):>6} photo(s)   {g.get('photoGroupId')}")
    print(f"\n{len(gs)} galler{'y' if len(gs) == 1 else 'ies'}.")


def cmd_gallery_create(a):
    cl = Client()
    Client.client = "ios"
    name = a.name.strip()
    if not name:
        sys.exit("Give the gallery a name.")
    if any(str(g.get("name", "")).strip().lower() == name.lower() for g in get_galleries(cl)):
        sys.exit(f"A gallery called '{name}' already exists.")
    res = cl.request("PUT", "photoGroups", body={"name": name})
    gid = (res or {}).get("photoGroupId") or ((res or {}).get("response") or {}).get("photoGroupId")
    print(f"Created gallery '{name}'" + (f" ({gid})" if gid else "") + ".")


def cmd_gallery_rename(a):
    cl = Client()
    Client.client = "ios"
    gs = get_galleries(cl)
    g = resolve_gallery(gs, a.name)
    if any(str(x.get("name", "")).strip().lower() == a.new_name.strip().lower() for x in gs if x is not g):
        sys.exit(f"A gallery called '{a.new_name}' already exists.")
    confirm(f"Rename gallery '{g.get('name')}' -> '{a.new_name}'", a.yes)
    cl.request("POST", f"photoGroups/{g['photoGroupId']}", body={"name": a.new_name.strip()})
    print("Renamed.")


def cmd_gallery_delete(a):
    cl = Client()
    Client.client = "ios"
    g = resolve_gallery(get_galleries(cl), a.name)
    confirm(f"Delete gallery '{g.get('name')}' ({g.get('count', '?')} photos)? "
            "The photos themselves are NOT deleted, only the gallery.", a.yes)
    cl.request("DELETE", f"photoGroups/{g['photoGroupId']}")
    print("Gallery deleted.")


def photo_groups_of(cl, pids: list[str]) -> dict[str, set]:
    """photoId -> set of gallery ids, read from each photo's own record (the
    gallery's photo listing can lag behind right after a change)."""
    def one(pid):
        try:
            return pid, set(map(str, photo_record(cl, pid).get("photoGroupIds") or []))
        except requests.HTTPError:
            return pid, None
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(one, pids))


def _gallery_change(a, adding: bool):
    cl = Client()
    Client.client = "ios"
    g = resolve_gallery(get_galleries(cl), a.name)
    gid = str(g["photoGroupId"])
    picked, names, problems = pick_photos(cl, a)
    pids = list(dict.fromkeys(str(p["photoId"]) for p, _ in picked))
    groups = photo_groups_of(cl, pids)
    ids = [pid for pid in pids if groups.get(pid) is None or ((gid in groups[pid]) != adding)]
    skipped = len(pids) - len(ids)
    if skipped:
        print(f"{skipped} photo(s) {'already in' if adding else 'not in'} the gallery; skipping.")
    if not ids:
        print("Nothing to change.")
        sys.exit(3 if problems else 0)
    confirm(f"{'Add' if adding else 'Remove'} {len(ids)} photo(s) {'to' if adding else 'from'} "
            f"'{g.get('name')}'?", a.yes)
    for i in range(0, len(ids), HD_BATCH):
        batch = ids[i:i + HD_BATCH]
        if adding:
            res = cl.request("POST", f"photoGroups/{gid}/batchAdd", body={"photoIds": batch})
        else:
            res = cl.request("DELETE", f"photoGroups/{gid}/batchDelete", body={"photoIds": batch})
        r = res.get("response") if isinstance(res, dict) and isinstance(res.get("response"), dict) else (res or {})
        if isinstance(r, dict) and (r.get("allPhotosProcessed") is False or r.get("success") is False):
            print(f"\n  Reveal's reply: {json.dumps(r)[:300]}")
        print(f"\r  sent {min(i + HD_BATCH, len(ids))}/{len(ids)}", end="", flush=True)
    print()
    # Confirm from the photos' own records.
    after = photo_groups_of(cl, ids)
    ok = [pid for pid in ids if after.get(pid) is not None and (gid in after[pid]) == adding]
    print(f"Done. Confirmed {len(ok)} of {len(ids)} photo(s) {'added to' if adding else 'removed from'} "
          f"'{g.get('name')}'.")
    if len(ok) < len(ids):
        for pid in ids:
            if pid not in ok:
                print(f"  not confirmed: {pid}  (gallery ids on the photo: {sorted(after.get(pid) or [])})")
        sys.exit(2)
    if problems:
        sys.exit(3)


def cmd_gallery_add(a):
    _gallery_change(a, True)


def cmd_gallery_remove(a):
    _gallery_change(a, False)


def cmd_gallery_download(a):
    cl = Client()
    Client.client = "ios"
    g = resolve_gallery(get_galleries(cl), a.name)
    names = {str(c.get("cameraId")): cam_name(c) for c in cl.cameras()}
    out = Path(a.out).expanduser() / "Galleries" / safe(str(g.get("name")))

    def listing():
        items = []
        # Same query the app uses for a gallery's photos.
        for page in cl.photos(None, photoGroupId=g["photoGroupId"], includeWeatherData="true",
                              videoThumbnails="true"):
            for p in page:
                t, url = photo_time(p), photo_url(p)
                if not (t and url):
                    continue
                stem = str(p.get("filename") or p.get("photoId"))
                stem = os.path.splitext(stem)[0] if stem.lower().endswith((".jpg", ".jpeg")) else stem
                ext = os.path.splitext(url.split("?")[0])[1] or ".jpg"
                dest = out / safe(names.get(str(p.get("cameraId"))) or p.get("cameraName") or "camera") \
                    / safe(f"{t.astimezone():%Y-%m-%d_%H%M%S}_{stem}{ext}")
                items.append((url, dest, p, t))
        return items

    todo = listing()
    count = g.get("count")
    for wait in (5, 10, 20):  # Reveal's gallery listing can trail a recent change
        if not (isinstance(count, int) and len(todo) < count):
            break
        print(f"  Reveal lists {len(todo)} of {count} photo(s) so far; checking again in {wait}s...")
        time.sleep(wait)
        todo = listing()
    if isinstance(count, int) and len(todo) < count:
        print(f"Note: Reveal says this gallery has {count} photo(s) but still lists only {len(todo)}. "
              "Run this again later to pick up the rest.")
    if a.dry_run:
        for _, d, _, _ in todo:
            print(d)
        print(f"{len(todo)} photo(s) would be downloaded.")
        return
    new, fail = fetch_files(todo)
    rows = [{"file": str(d.relative_to(out)), "camera_id": str(p.get("cameraId", "")),
             "camera_name": names.get(str(p.get("cameraId")), ""), "taken_local": t.astimezone().isoformat(),
             "photo_id": p.get("photoId", ""), "metadata": json.dumps(p.get("metadata", ""))}
            for _, d, p, t in new]
    append_csv(out / "manifest.csv", MANIFEST_COLS, rows)
    if a.exif and new:
        stamp_exif(cl, [(d, p, t) for _, d, p, t in new], names)
    print(f"Gallery '{g.get('name')}': {len(new)} new, {len(todo) - len(new) - fail} already saved, "
          f"{fail} failed. Folder: {out.resolve()}")
    if fail:
        sys.exit(2)


def fetch_files(todo, workers: int = 4):
    """Download (url, dest, p, t) items, skipping files already on disk. Returns (new_items, failed_count)."""
    def one(item):
        url, dest, _, _ = item
        if dest.exists() and dest.stat().st_size > 0:
            return "skip"
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        for attempt in range(3):
            try:
                with requests.get(url, stream=True, timeout=300) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 16):
                            f.write(chunk)
                tmp.replace(dest)
                return "ok"
            except requests.RequestException:
                time.sleep(2 ** attempt)
        return "fail"
    new, fail = [], 0
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (item, res) in enumerate(zip(todo, ex.map(one, todo)), 1):
            if res == "ok":
                new.append(item)
            fail += res == "fail"
            print(f"\r  {i}/{len(todo)}", end="", flush=True)
    if todo:
        print()
    return new, fail


# ------------------------------------------------------------------ videos ----
VIDEO_STATE = ".reveal-video-state.json"


def video_pages(cl, camera_ids=None, size=100):
    page = 0
    while page < 10000:
        res = cl.get("videos", {"size": size, "page": page, "cameraIds": camera_ids})
        r = res.get("response", res) if isinstance(res, dict) else {}
        vids = [v for v in (r.get("videos") or []) if isinstance(v, dict)]
        yield vids
        if len(vids) < size:
            return
        page += 1


def select_videos(cl, a):
    start = local_day(a.date_from) if a.date_from else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = local_day(a.date_to, end=True) if a.date_to else datetime.now().astimezone() + timedelta(days=1)
    cams = resolve_cameras(cl, a.camera)
    names = {str(c.get("cameraId")): cam_name(c) for c in cams}
    out = []
    for vids in video_pages(cl, ",".join(names) if a.camera else None):
        times = [photo_time(v) for v in vids]
        for v, t in zip(vids, times):
            if t and start <= t < end and str(v.get("cameraId")) in names:
                out.append((v, t))
        known = [t for t in times if t]
        if known and known[0] >= known[-1] and all(t < start for t in known):
            break
        if a.limit and len(out) >= a.limit:
            return out[: a.limit], names
    return out, names


def cmd_video_list(a):
    cl = Client()
    Client.client = "ios"
    vids, names = select_videos(cl, a)
    for v, t in vids:
        print(f"  {t.astimezone():%Y-%m-%d %H:%M}  {names.get(str(v.get('cameraId')), '?'):20} "
              f"{str(v.get('filename') or ''):10} {v.get('videoId')}" + ("" if v.get("videoUrl") else "  (not ready)"))
    print(f"\n{len(vids)} video(s).")


def cmd_video_download(a):
    cl = Client()
    Client.client = "ios"
    base = Path(a.out).expanduser()
    st_file = base / VIDEO_STATE
    got = set(json.loads(st_file.read_text()).get("downloaded", [])) if st_file.exists() else set()
    vids, names = select_videos(cl, a)
    out = base / "Videos"
    todo = []
    for v, t in vids:
        vid, url = str(v.get("videoId")), v.get("videoUrl")
        if not url or (vid in got and not a.again):
            continue
        stem = str(v.get("filename") or vid)
        stem = os.path.splitext(stem)[0]
        ext = os.path.splitext(url.split("?")[0])[1] or ".mp4"
        dest = out / safe(names.get(str(v.get("cameraId"))) or v.get("cameraName") or "camera") \
            / safe(f"{t.astimezone():%Y-%m-%d_%H%M%S}_{stem}{ext}")
        todo.append((url, dest, v, t))
    if not todo:
        print("No new videos.")
        return
    if a.dry_run:
        for _, d, _, _ in todo:
            print(d)
        print(f"{len(todo)} video(s) would be downloaded.")
        return
    new, fail = fetch_files(todo, workers=2)
    for _, d, v, _ in todo:
        if d.exists():
            got.add(str(v.get("videoId")))
    rows = [{"file": str(d.relative_to(out)), "camera_id": str(v.get("cameraId", "")),
             "camera_name": names.get(str(v.get("cameraId")), ""), "taken_local": t.astimezone().isoformat(),
             "video_id": v.get("videoId", ""), "thumbnail_photo_id": v.get("thumbnailId") or v.get("photoId", "")}
            for _, d, v, t in new]
    append_csv(out / "manifest.csv", ["file", "camera_id", "camera_name", "taken_local", "video_id",
                                      "thumbnail_photo_id"], rows)
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (VIDEO_STATE + ".tmp")
    tmp.write_text(json.dumps({"downloaded": sorted(got)}))
    tmp.replace(st_file)
    print(f"Saved {len(new)} video(s) to {out.resolve()}" + (f"; {fail} failed" if fail else ""))
    if fail:
        sys.exit(2)


def cmd_video_request(a):
    cl = Client()
    Client.client = "ios"
    picked, names, problems = pick_photos(cl, a)
    ids = list(dict.fromkeys(str(p["photoId"]) for p, _ in picked))
    if not ids:
        print("Nothing to request.")
        sys.exit(3 if problems else 0)
    confirm(f"Request video clips for {len(ids)} photo(s)? Cameras upload them at their next check-in; "
            "this may count against your plan.", a.yes)
    accepted = refused = 0
    for i in range(0, len(ids), HD_BATCH):
        batch = ids[i:i + HD_BATCH]
        res = cl.request("POST", "photos/batchVideoRequest", body={"photoIds": batch})
        r = res.get("response") if isinstance(res, dict) and isinstance(res.get("response"), dict) else (res or {})
        ref = r.get("videosRefused") or 0
        ref = len(ref) if isinstance(ref, list) else int(ref or 0)
        refused += ref
        accepted += len(batch) - ref
    print(f"Done. {accepted} video request(s) accepted" + (f", {refused} refused." if refused else ".")
          + "\nRun 'video download' after the cameras' next check-in to get them.")
    if problems:
        sys.exit(3)


# ------------------------------------------------------------------ status ----
def cmd_status(a):
    cl = Client()
    Client.client = "ios"
    rows, warns = [], []
    now = datetime.now().astimezone()
    for c in resolve_cameras(cl, a.camera):
        cid = str(c.get("cameraId"))
        cam = c
        if not isinstance(c.get("status"), dict):
            r = cl.get(f"cameras/{cid}")
            cam = r.get("response", r)
        st = cam.get("status") or {}
        name = cam_name(cam) or cam_name(c)
        batt = st.get("batteryLevel")
        mem, lim = st.get("memory"), st.get("memoryLimit")
        try:
            used = round((float(lim) - float(mem)) * 100 / float(lim)) if lim else None
        except (TypeError, ValueError):
            used = None
        seen = parse_ts(st.get("lastTransmissionTimestamp"))
        ago_h = (now - seen).total_seconds() / 3600 if seen else None
        row = {"camera": name, "camera_id": cid, "battery": batt, "signal": st.get("signal"),
               "sd_used_percent": used, "last_checkin": seen.astimezone().isoformat() if seen else None,
               "hours_since_checkin": round(ago_h, 1) if ago_h is not None else None,
               "temperature": st.get("temperature"), "power_source": st.get("voltagesource"),
               "firmware": cam.get("firmwareVersion") or st.get("firmwareVersion"),
               "hardware": cam.get("hardwareVersion"), "warnings": []}
        row["signal_percent"], row["signal_label"] = signal_info(row["signal"], row["hardware"])
        try:
            if batt is not None and float(batt) < a.battery_warn:
                row["warnings"].append(f"battery {batt}%")
        except (TypeError, ValueError):
            pass
        if used is not None and used >= a.sd_warn:
            row["warnings"].append(f"SD card {used}% full")
        st_service = service_state(cam)
        row["service"] = st_service
        if st_service in ("paused", "pause pending"):
            row["warnings"].append(f"service {st_service}")
        if st_service != "paused" and (ago_h is None or ago_h > a.stale_hours):
            row["warnings"].append("no check-in for " + (f"{ago_h:.0f} h" if ago_h is not None else "unknown time"))
        rows.append(row)
        warns += [(name, w) for w in row["warnings"]]
    if a.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"{'Camera':22} {'Battery':>8} {'Signal':17} {'SD used':>8}  {'Last check-in':24} {'Firmware':10}")
        for r in rows:
            last = (f"{parse_ts(r['last_checkin']).astimezone():%Y-%m-%d %H:%M}" +
                    f" ({r['hours_since_checkin']:.0f}h)") if r["last_checkin"] else "unknown"
            pct = lambda v: f"{v}%" if v not in (None, "") else "?"
            sig = lambda r: (f"{r['signal_percent']:>3}% {r['signal_label']}" if r["signal_percent"] is not None
                             else "?")
            print(f"{r['camera'][:22]:22} {pct(r['battery']):>8} {sig(r):17} "
                  f"{pct(r['sd_used_percent']):>8}  {last:24} {str(r['firmware'] or '?'):10}"
                  + ("   ! " + "; ".join(r["warnings"]) if r["warnings"] else ""))
        print(f"\n{len(rows)} camera(s), {len(warns)} warning(s).")
    if warns and a.fail_on_warn:
        sys.exit(4)


def signal_info(value, hardware):
    """Signal as the web portal shows it: (% of the model's top value, label).
    Gen 1 cameras (hardware R1) report 1-5; later models report 0-4."""
    try:
        v = int(float(value))
    except (TypeError, ValueError):
        return None, None
    gen1 = hardware is None or "R1" in str(hardware).upper()
    top = 5 if gen1 else 4
    v = max(0, min(v, top))
    if v >= 4:
        label = "Very strong"
    else:
        label = {3: "Strong", 2: "Moderate"}.get(v, "Weak")
    return round(v * 100 / top), label


# ------------------------------------------------------------ service ----
# Camera Actions in the iOS app. Pause is POST cameras/v2/{id}/suspend (no body): the camera
# stays active and gets pendingCancellation: true, so service stops at the end of the billing
# cycle. Resume is POST cameras/v2/{id}/reactivate?billingCycle=..&planTier=.. (no body), which
# clears a pending pause; after the cycle has ended it restarts service and may charge the card.

def _account_record(cl) -> dict:
    try:
        res = cl.get("account")
    except requests.HTTPError:
        return {}
    return res.get("response", res) if isinstance(res, dict) else {}


def _subscription(cl, rec: dict = None) -> dict:
    """Only the subscription part of the account record (it also holds personal details)."""
    rec = _account_record(cl) if rec is None else rec
    sub = rec.get("subscription")
    return sub if isinstance(sub, dict) else {}


def account_addons(rec: dict, cams: list, accessories: list) -> list:
    """Add-ons on the account. Reads only these fields; the record also holds personal details."""
    acct = rec.get("account") if isinstance(rec.get("account"), dict) else {}
    sub = rec.get("subscription") if isinstance(rec.get("subscription"), dict) else {}
    out = []
    x = ((acct.get("proXtraInfo") or {}).get("reveal") if isinstance(acct.get("proXtraInfo"), dict) else None) \
        or acct.get("proXtra")
    if isinstance(x, dict) and x.get("planStatus"):
        out.append({"addon": "Xtra", "status": x.get("planStatus"), "detail": x.get("xtraTier") or ""})
    tiers = sub.get("overageProtection") or []
    out.append({"addon": "Overage protection", "status": "on" if tiers else "off",
                "detail": ", ".join(map(str, tiers)) if isinstance(tiers, list) else ""})
    live = [cam_name(c) for c in cams
            if c.get("proLive") or ((c.get("livestreamSessions") or {}).get("quota") or 0) > 0]
    if live:
        out.append({"addon": "Live View", "status": "on", "detail": ", ".join(live)})
    if accessories:
        out.append({"addon": "Accessories", "status": f"{len(accessories)} connected",
                    "detail": ", ".join(str(a.get("model") or a.get("type") or a.get("name") or "?")
                                        for a in accessories)})
    for key, label in (("hdPhotoUsage", "HD photos used"), ("videoUsage", "Videos used")):
        if isinstance(sub.get(key), (int, float)):
            out.append({"addon": label, "status": f"{sub[key]:,}", "detail": "Reveal's counter"})
    return out


def _cycle_info(sub: dict, billing: str) -> dict:
    info = sub.get("yearlySubInfo" if str(billing).startswith("year") else "monthlySubInfo")
    return info if isinstance(info, dict) else {}


def _epoch_local(v):
    return datetime.fromtimestamp(float(v)).astimezone() if isinstance(v, (int, float)) else None


def service_state(cam: dict) -> str:
    if str(cam.get("registrationStatus", "")).lower() == "suspended":
        return "paused"
    if cam.get("pendingCancellation"):
        return "pause pending"
    return str(cam.get("registrationStatus") or "?")


def _api_error(e: requests.HTTPError) -> str:
    try:
        d = e.response.json()
        return d.get("message") or d.get("messageCode") or str(e.response.status_code)
    except ValueError:
        return f"HTTP {e.response.status_code}"


def cmd_service(a):
    """Pause, resume or show cameras' service, like Camera Actions in the app."""
    cl = Client()
    Client.client = "ios"
    use_all = getattr(a, "all", False)
    if a.service_cmd != "show" and not a.camera and not use_all:
        sys.exit("Say which camera(s): --camera ID or NAME (repeatable), or --all.")
    if use_all and a.camera:
        sys.exit("Use --camera or --all, not both.")
    cams = resolve_cameras(cl, None if use_all else a.camera)
    sub = _subscription(cl)
    rows = []
    for c in cams:
        cid = str(c.get("cameraId"))
        r = cl.get(f"cameras/{cid}")
        cam = r.get("response", r)
        end = _epoch_local(_cycle_info(sub, cam.get("billingCycle") or "month").get("cycleEndTime"))
        rows.append((cid, cam_name(cam) or cam_name(c), cam, end))
    if a.service_cmd == "show":
        if a.json:
            print(json.dumps([{"camera": n, "camera_id": cid, "state": service_state(cam),
                               "plan": cam.get("planTier"), "billing": cam.get("billingCycle"),
                               "cycle_ends": end.isoformat() if end else None} for cid, n, cam, end in rows], indent=2))
            return
        print(f"{'Camera':22} {'Service':14} {'Plan':13} {'Billing':8} Cycle ends")
        for cid, n, cam, end in rows:
            print(f"{n[:22]:22} {service_state(cam):14} {str(cam.get('planTier') or '?'):13} "
                  f"{str(cam.get('billingCycle') or '?'):8} {f'{end:%Y-%m-%d %H:%M}' if end else '?'}")
        return

    pause = a.service_cmd == "pause"
    todo, skip = [], []
    for cid, n, cam, end in rows:
        st = service_state(cam)
        if pause and st in ("paused", "pause pending"):
            skip.append(f"{n}: already {st}")
        elif not pause and st not in ("paused", "pause pending"):
            skip.append(f"{n}: not paused ({st})")
        else:
            todo.append((cid, n, cam, end, st))
    for x in skip:
        print("Skipping " + x)
    if not todo:
        print("Nothing to do.")
        return
    print("Planned:")
    for cid, n, cam, end, st in todo:
        when = f"{end:%Y-%m-%d %H:%M}" if end else "the end of the billing cycle"
        if pause:
            print(f"  {n} ({cid}): pause service. It keeps sending photos until {when}, then stops "
                  f"until you resume it. You can undo this with 'reveal service resume' before then.")
        elif st == "pause pending":
            print(f"  {n} ({cid}): cancel the pending pause. Service carries on; no charge.")
        else:
            print(f"  {n} ({cid}): restart service on the {cam.get('planTier')} plan "
                  f"({cam.get('billingCycle')}ly). This may charge your card on file.")
    if a.dry_run:
        print("\nDry run - nothing sent.")
        return
    if not a.yes:
        if use_all:
            phrase = f"{a.service_cmd} {len(todo)} camera{'s' if len(todo) != 1 else ''}"
            typed = input(f"\nType '{phrase}' to confirm: ").strip()
            ok = " ".join(typed.lower().split()) == phrase
        else:
            names = ", ".join(n for _, n, _, _, _ in todo)
            typed = input(f"\nType the camera name{'s' if len(todo) > 1 else ''} to confirm ({names}): ").strip()
            ok = typed.lower() == names.lower()
        if not ok:
            sys.exit("Didn't match; nothing sent.")
    for cid, n, cam, end, st in todo:
        try:
            if pause:
                res = cl.request("POST", f"cameras/v2/{cid}/suspend")
            else:
                res = cl.request("POST", f"cameras/v2/{cid}/reactivate",
                                 params={"billingCycle": cam.get("billingCycle") or "month",
                                         "planTier": cam.get("planTier")})
        except requests.HTTPError as e:
            msg = _api_error(e)
            hint = " Finish it in the Reveal app." if "client action" in msg.lower() or "payment" in msg.lower() else ""
            print(f"  {n}: refused - {msg}.{hint}")
            continue
        new = ((res.get("response") or {}).get("camera") or {}) if isinstance(res, dict) else {}
        now = service_state(new) if new else None
        ok = (now in ("pause pending", "paused")) if pause else (now not in (None, "paused", "pause pending"))
        print(f"  {n}: {'done - ' + now if ok else 'server did not confirm - check with reveal service show'}")


def cmd_plan(a):
    """Your subscription, account balance, and Reveal's current plan and add-on prices."""
    cl = Client()
    Client.client = "ios"
    rec = _account_record(cl)
    sub = _subscription(cl, rec)
    try:
        acc = cl.get("accessories")
        acc = acc.get("response", acc)
        acc = acc.get("accessories", acc) if isinstance(acc, dict) else acc
        acc = acc if isinstance(acc, list) else []
    except requests.HTTPError:
        acc = []
    addons_on = account_addons(rec, cl.cameras(), acc)
    try:
        bal = cl.get("account/balance").get("response", {}).get("balance")
    except requests.HTTPError:
        bal = None
    try:
        plans = cl.get("plans").get("response", {}).get("plansV2") or []
    except requests.HTTPError:
        plans = []
    try:
        addons = cl.get("pricing/addons").get("response", {}).get("addons") or []
    except requests.HTTPError:
        addons = []
    cycles = []
    for key in ("monthlySubInfo", "yearlySubInfo"):
        info = sub.get(key)
        if isinstance(info, dict) and info:
            cycles.append({"billing": info.get("billingCycle") or key[:-7], "status": info.get("planStatus"),
                           "camera_slots": info.get("cameraQuota"),
                           "cycle_start": (_epoch_local(info.get("cycleStartTime")) or None),
                           "cycle_end": (_epoch_local(info.get("cycleEndTime")) or None),
                           "cancelling": bool(info.get("pendingCancellation"))})
    if a.json:
        out = {"subscriptions": [{**c, "cycle_start": c["cycle_start"].isoformat() if c["cycle_start"] else None,
                                  "cycle_end": c["cycle_end"].isoformat() if c["cycle_end"] else None} for c in cycles],
               "photo_quota": sub.get("photoQuota"), "overage_protection": sub.get("overageProtection"),
               "balance": bal, "addons_on_account": addons_on, "plans": plans, "addon_prices": addons}
        print(json.dumps(out, indent=2))
        return
    if not cycles:
        print("No subscription found on this account.")
    for c in cycles:
        slots = ", ".join(f"{t} {n}" for t, n in (c["camera_slots"] or {}).items() if n) or "?"
        label = "Yearly" if str(c["billing"]).startswith("year") else "Monthly"
        print(f"{label} subscription: {c['status'] or '?'}"
              + ("  (cancels at the end of this cycle)" if c["cancelling"] else ""))
        print(f"  Camera slots: {slots}")
        if c["cycle_start"] and c["cycle_end"]:
            print(f"  Current cycle: {c['cycle_start']:%Y-%m-%d %H:%M} to {c['cycle_end']:%Y-%m-%d %H:%M}")
    q = {k: v for k, v in (sub.get("photoQuota") or {}).items() if v}
    if q:
        print("  Photo allowance: " + ", ".join(f"{k} {v:,}" for k, v in q.items()))
    if addons_on:
        print("\nAdd-ons on your account:")
        for ad in addons_on:
            print(f"  {ad['addon']:20} {ad['status']:12} {ad['detail']}".rstrip())
    if bal is not None:
        print()
        print(f"Account balance: ${bal / 100:,.2f}" if isinstance(bal, (int, float)) else f"Account balance: {bal}")
    if plans:
        print("\nPlans (price per camera; first camera / each additional):")
        for pl in sorted(plans, key=lambda x: str(x.get("sortKey"))):
            m, y = pl.get("monthlyPlan") or {}, pl.get("yearlyPlan") or {}
            name = m.get("planName") or y.get("planName") or "?"
            quota = (m.get("metadata") or y.get("metadata") or {}).get("photoMonthlyQuota")
            q_txt = "unlimited" if str(quota) == "-1" else f"{quota} photos/month" if quota else ""
            price = lambda p: f"${p.get('firstUnitPrice')} / ${p.get('nextUnitPrice')}" if p else "-"
            print(f"  {name:13} {q_txt:18} monthly {price(m):14} yearly {price(y)}")
    if addons:
        print("\nAdd-on prices:")
        for ad in addons:
            if ad.get("billingCycle"):
                bc = ad["billingCycle"]
                txt = " / ".join(f"{(bc.get(k) or {}).get('displayPrice')} {k}ly" for k in ("month", "year") if bc.get(k))
            else:
                txt = ad.get("displayPrice", "?") + (f" for {ad['quota']}" if ad.get("quota") else "")
            print(f"  {ad.get('pricingId', '?'):18} {txt}")


# ------------------------------------------------------------------ export ----
def cmd_export(a):
    cl = Client()
    Client.client = "ios"
    start = local_day(a.date_from) if a.date_from else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = local_day(a.date_to, end=True) if a.date_to else datetime.now().astimezone() + timedelta(days=1)
    cams = resolve_cameras(cl, a.camera)
    names = {str(c.get("cameraId")): cam_name(c) for c in cams}
    try:
        tag_names = {str(t.get("tagId")): t.get("name") for t in get_tags(cl)}
    except requests.HTTPError:
        tag_names = {}
    params = dict(tag_params(cl, a), includeWeatherData="true")
    rows, scanned = [], 0
    for page in cl.photos(",".join(names) if a.camera else None, **params):
        scanned += len(page)
        times = [photo_time(p) for p in page]
        for p, t in zip(page, times):
            if t and start <= t < end and str(p.get("cameraId")) in names:
                rows.append(photo_meta(p, names, tag_names))
        shown = min(len(rows), a.limit) if a.limit else len(rows)
        print(f"\r  scanned {scanned} photos, {shown} match", end="", flush=True, file=sys.stderr)
        known = [t for t in times if t]
        if known and known[0] >= known[-1] and all(t < start for t in known):
            break
        if a.limit and len(rows) >= a.limit:
            rows = rows[: a.limit]
            break
    print(file=sys.stderr)
    if rows and tag_names:
        # The photo list doesn't include tags, so ask Reveal for each tag's photos instead.
        want = {r["photo_id"] for r in rows}
        found: dict[str, list[str]] = {}
        for tid, tname in tag_names.items():
            for page in cl.photos(",".join(names) if a.camera else None, tagIds=tid):
                for p in page:
                    if str(p.get("photoId")) in want:
                        found.setdefault(str(p.get("photoId")), []).append(str(tname))
                times = [photo_time(p) for p in page]
                known = [t for t in times if t]
                if known and known[0] >= known[-1] and all(t < start for t in known):
                    break
        for r in rows:
            if not r["tags"] and r["photo_id"] in found:
                r["tags"] = "|".join(found[r["photo_id"]])
    fmt = a.format or ("json" if a.out and a.out.lower().endswith(".json") else "csv")
    out = Path(a.out or f"reveal-export_{datetime.now():%Y-%m-%d_%H%M%S}.{fmt}").expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        out.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    else:
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=EXPORT_COLS)
            w.writeheader()
            w.writerows(rows)
    print(f"Exported {len(rows)} photo record(s) to {out.resolve()}")


# -------------------------------------------------------------------- EXIF ----
def _need_piexif():
    try:
        import piexif  # noqa: F401
        return piexif
    except ImportError:
        sys.exit("EXIF writing needs the 'piexif' package: pip install piexif")


def _rational(x: float):
    d = int(x)
    m_f = (x - d) * 60
    m = int(m_f)
    s = round((m_f - m) * 60 * 10000)
    return ((d, 1), (m, 1), (s, 10000))


def write_exif(path: Path, taken: datetime, camera: str = "", hardware: str = "", gps=None) -> bool:
    """Stamp a JPEG with the capture time, camera name and (optionally) the camera's map pin."""
    piexif = _need_piexif()
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            return False
    try:
        ex = piexif.load(str(path))
    except Exception:
        ex = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    loc = taken.astimezone()
    stamp = loc.strftime("%Y:%m:%d %H:%M:%S").encode()
    off = loc.strftime("%z")
    off = (off[:3] + ":" + off[3:]).encode() if off else b""
    ex["0th"][piexif.ImageIFD.Make] = b"Tactacam"
    ex["0th"][piexif.ImageIFD.Model] = (f"Reveal {hardware}".strip()).encode()
    if camera:
        ex["0th"][piexif.ImageIFD.ImageDescription] = camera.encode("utf-8")
    ex["0th"][piexif.ImageIFD.DateTime] = stamp
    ex["Exif"][piexif.ExifIFD.DateTimeOriginal] = stamp
    ex["Exif"][piexif.ExifIFD.DateTimeDigitized] = stamp
    if off and hasattr(piexif.ExifIFD, "OffsetTimeOriginal"):
        ex["Exif"][piexif.ExifIFD.OffsetTimeOriginal] = off
        ex["Exif"][piexif.ExifIFD.OffsetTime] = off
    if gps:
        lat, lon = gps
        ex["GPS"] = {piexif.GPSIFD.GPSVersionID: (2, 3, 0, 0),
                     piexif.GPSIFD.GPSLatitudeRef: b"N" if lat >= 0 else b"S",
                     piexif.GPSIFD.GPSLatitude: _rational(abs(lat)),
                     piexif.GPSIFD.GPSLongitudeRef: b"E" if lon >= 0 else b"W",
                     piexif.GPSIFD.GPSLongitude: _rational(abs(lon))}
    try:
        data = piexif.dump(ex)
    except Exception:
        # Some cameras (HD originals) store tags in a type piexif won't write back, e.g. DigitalZoomRatio
        # as a whole number. Drop the maker note and preview, convert what can be converted, drop the rest.
        ex["Exif"].pop(piexif.ExifIFD.MakerNote, None)
        ex["thumbnail"], ex["1st"] = None, {}
        _fix_exif_types(ex, piexif)
        data = piexif.dump(ex)
    piexif.insert(data, str(path))
    return True


def _fix_exif_types(ex: dict, piexif) -> None:
    """Convert tag values to the type piexif expects for that tag; drop tags it still can't write."""
    from fractions import Fraction

    def rat(v):
        f = Fraction(v).limit_denominator(1000000)
        return (f.numerator, f.denominator)

    def conv(v, typ):
        if typ in (5, 10):  # RATIONAL / SRATIONAL
            if isinstance(v, (int, float)):
                return rat(v)
            if isinstance(v, tuple) and v and all(isinstance(x, (int, float)) for x in v) and len(v) != 2:
                return tuple(rat(x) for x in v)
        elif typ in (1, 3, 4, 9):  # BYTE / SHORT / LONG / SLONG
            if isinstance(v, tuple) and len(v) == 2 and all(isinstance(x, int) for x in v) and v[1]:
                return round(v[0] / v[1])
            if isinstance(v, float):
                return round(v)
        elif typ == 2 and isinstance(v, (int, float)):  # ASCII
            return str(v).encode()
        return v

    for ifd in ("0th", "Exif", "GPS", "Interop"):
        tags = ex.get(ifd)
        if not isinstance(tags, dict):
            continue
        for tag in list(tags):
            info = piexif.TAGS.get(ifd, {}).get(tag)
            if info is None:
                del tags[tag]
                continue
            tags[tag] = conv(tags[tag], info["type"])
            probe = {"0th": {}, "Exif": {}, "GPS": {}, "Interop": {}, "1st": {}, "thumbnail": None}
            probe[ifd] = {tag: tags[tag]}
            try:
                piexif.dump(probe)
            except Exception:
                del tags[tag]


def stamp_exif(cl, items, names: dict, use_gps: bool = True) -> int:
    """items: (path, photo_record_or_None, taken_datetime). Camera pins are looked up once per camera."""
    _need_piexif()
    pins, hw = {}, {}
    n = 0
    for path, p, t in items:
        cid = str((p or {}).get("cameraId", "")) if p else ""
        if use_gps and cid and cid not in pins:
            try:
                r = cl.get(f"cameras/{cid}")
                cam = r.get("response", r)
                g = _gps_of(cam)
                pins[cid] = g[:2] if g else None
                hw[cid] = cam.get("hardwareVersion", "")
            except requests.HTTPError:
                pins[cid] = None
        try:
            if write_exif(Path(path), t, names.get(cid, "") or (p or {}).get("cameraName", ""),
                          hw.get(cid, "") or (p or {}).get("hardwareVersion", ""), pins.get(cid) if use_gps else None):
                n += 1
        except Exception as e:  # never fail a download over EXIF
            print(f"  EXIF skipped for {Path(path).name}: {e}")
    return n


def cmd_exif(a):
    """Add EXIF to photos already downloaded, using the manifest.csv files in a folder."""
    cl = Client()
    Client.client = "ios"
    root = Path(a.folder).expanduser()
    if not root.is_dir():
        sys.exit(f"Folder not found: {root}")
    items, names = [], {}
    for man in root.rglob("manifest.csv"):
        with open(man, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                path = man.parent / row.get("file", "")
                t = parse_ts(row.get("taken_local"))
                if not (t and path.is_file() and path.suffix.lower() in (".jpg", ".jpeg")):
                    continue
                cid = row.get("camera_id", "")
                names[cid] = row.get("camera_name", "") or names.get(cid, "")
                items.append((path, {"cameraId": cid, "cameraName": row.get("camera_name", "")}, t))
    if not items:
        print("No downloaded JPEGs found (looked for manifest.csv files).")
        return
    if a.dry_run:
        print(f"{len(items)} photo(s) would get EXIF data.")
        return
    n = stamp_exif(cl, items, names, use_gps=not a.no_gps)
    print(f"Wrote EXIF to {n} photo(s) under {root.resolve()}.")


# ------------------------------------------------------------------ config ----
CONFIG_FILE = Path(os.environ.get("REVEAL_CONFIG", Path.home() / ".config" / "reveal-cli" / "config.toml"))
CONFIG_KEYS = {  # key -> (argument name, commands it applies to)
    "client": ("client", None), "ua": ("ua", None),
    "photos_dir": ("out", {"download", "hd download", "video download", "gallery download"}),
    "workers": ("workers", {"download"}),
    "with_weather": ("with_weather", {"download"}),
    "exif": ("exif", {"download", "hd download", "gallery download"}),
}
ARG_DEFAULTS = {"out": "reveal-photos", "workers": 4, "with_weather": False, "exif": False}
CONFIG_TEMPLATE = '''# reveal_cli settings. Command-line options always win over these.
# Uncomment and edit the lines you want.

# client = "ios"                      # identify as the iPhone app by default
# photos_dir = "~/trailcam-photos"    # default --out for download, hd/video/gallery download
# workers = 4                         # parallel downloads
# with_weather = true                 # add weather columns to download manifests
# exif = true                         # write EXIF (time, camera, map pin) into downloaded photos
'''


def load_config(path: Path = None) -> dict:
    path = path or CONFIG_FILE
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    try:
        try:
            import tomllib as _toml
        except ImportError:
            import tomli as _toml
        data = _toml.loads(text)
    except ImportError:  # tiny fallback parser: key = value lines
        data = {}
        for ln in text.splitlines():
            ln = ln.split("#", 1)[0].strip()
            if "=" not in ln or ln.startswith("["):
                continue
            k, v = (x.strip() for x in ln.split("=", 1))
            if v[:1] in "\"'":
                v = v[1:-1]
            elif v.lower() in ("true", "false"):
                v = v.lower() == "true"
            elif re.fullmatch(r"-?\d+", v):
                v = int(v)
            data[k] = v
    except Exception as e:
        sys.exit(f"Can't read {path}: {e}")
    unknown = set(data) - set(CONFIG_KEYS)
    if unknown:
        print(f"Note: ignoring unknown setting(s) in {path}: {', '.join(sorted(unknown))}", file=sys.stderr)
    return {k: v for k, v in data.items() if k in CONFIG_KEYS}


def apply_config(a, cfg: dict) -> None:
    path = " ".join(x for x in (a.cmd, getattr(a, "sub_cmd", None)) if x)
    for key, val in cfg.items():
        dest, cmds = CONFIG_KEYS[key]
        if cmds is None:
            if getattr(a, dest, None) is None:
                setattr(a, dest, os.path.expanduser(val) if isinstance(val, str) else val)
        elif path in cmds and hasattr(a, dest) and getattr(a, dest) == ARG_DEFAULTS.get(dest):
            setattr(a, dest, os.path.expanduser(val) if isinstance(val, str) else val)


def cmd_config_show(a):
    print(f"Config file: {CONFIG_FILE}" + ("" if CONFIG_FILE.exists() else "  (not created yet)"))
    cfg = load_config()
    for k in CONFIG_KEYS:
        print(f"  {k:14} {cfg.get(k, '(default)')}")
    print("Create a template with: reveal config init")


def cmd_config_init(a):
    if CONFIG_FILE.exists() and not a.force:
        sys.exit(f"{CONFIG_FILE} already exists (use --force to overwrite).")
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    print(f"Wrote {CONFIG_FILE}. Edit it to set your defaults.")



def main(argv=None):
    ap = argparse.ArgumentParser(prog="reveal", description="Unofficial Tactacam Reveal CLI")
    ap.add_argument("--client", choices=["web", "ios"], default=None,
                    help="identify as the web portal (default) or the iOS app")
    ap.add_argument("--no-config", action="store_true", help=f"ignore the config file ({CONFIG_FILE})")
    ap.add_argument("--version", action="version", version=f"reveal {__version__}",
                    help="show the version and exit")
    ap.add_argument("--ua", help=f"mobile user-agent string for --client ios (default {MOBILE_UA})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def selectors(q, ids=True, tags=True):
        q.add_argument("--from", dest="date_from", metavar="DATE", help="taken on or after this day")
        q.add_argument("--to", dest="date_to", metavar="DATE", help="taken on or before this day")
        q.add_argument("--camera", action="append", metavar="ID or NAME", help="limit to cameras (repeatable)")
        if ids:
            q.add_argument("--photo-id", action="append", metavar="ID",
                           help="a photo: full photo ID, or camera file number (e.g. W1000521) with exactly one "
                                "--camera (repeatable)")
            q.add_argument("--ids-file", metavar="CSV", help="CSV with camera and photo_id columns")
        if tags:
            q.add_argument("--tag", action="append", metavar="NAME", help="only photos with this tag (repeatable)")
            q.add_argument("--untagged", action="store_true", help="only photos with no tag")
        q.add_argument("--limit", type=int, help="at most N items (newest first)")

    p = sub.add_parser("login", help="sign in and store tokens")
    p.add_argument("--email")
    p.set_defaults(fn=cmd_login)

    sub.add_parser("logout", help="delete stored tokens").set_defaults(fn=cmd_logout)

    p = sub.add_parser("cameras", help="list cameras")
    p.add_argument("--json", action="store_true", help="print the raw API response")
    p.set_defaults(fn=cmd_cameras)

    p = sub.add_parser("download", help="download photos (all, or a date range)")
    p.add_argument("--from", dest="date_from", metavar="DATE", help="inclusive; default: no limit (all photos)")
    p.add_argument("--to", dest="date_to", metavar="DATE", help="inclusive; default today")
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
    p.add_argument("--tag", action="append", metavar="NAME", help="only photos with this tag (repeatable)")
    p.add_argument("--untagged", action="store_true", help="only photos with no tag")
    p.add_argument("--with-weather", action="store_true", help="add weather columns to manifest.csv")
    p.add_argument("--exif", action="store_true", help="write time, camera name and map pin into each photo's EXIF")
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
    p.add_argument("--from", dest="date_from", metavar="DATE", help="photos taken on or after this day")
    p.add_argument("--to", dest="date_to", metavar="DATE", help="photos taken on or before this day")
    p.add_argument("--older-than", type=int, metavar="DAYS", help="photos taken more than DAYS days ago")
    p.add_argument("--camera", action="append", metavar="ID or NAME", help="limit to cameras (repeatable)")
    p.add_argument("--only-downloaded", metavar="FOLDER",
                   help="only delete photos already saved under FOLDER (e.g. your Reveal_Pictures folder)")
    p.add_argument("--limit", type=int, help="at most N photos (use 1 for a first test)")
    p.add_argument("--report", nargs="?", const="", metavar="CSV",
                   help="write the full list of photos to a CSV (default name: reveal-delete-preview_<time>.csv)")
    p.add_argument("--yes-delete", action="store_true", help="actually delete (otherwise preview only)")
    p.add_argument("--one-at-a-time", action="store_true",
                   help="delete with one request per photo instead of batches of 25 (slower)")
    p.add_argument("--confirm-count", type=int, metavar="N",
                   help="for unattended runs: delete only if exactly N photos match (skips typing)")
    p.set_defaults(fn=cmd_delete)

    p = sub.add_parser("hd", help="request and download full-resolution (HD) photos")
    hsub = p.add_subparsers(dest="hd_cmd", required=True)
    for nm, fn, hlp in (("request", cmd_hd_request, "ask cameras to upload HD originals"),
                        ("download", cmd_hd_download, "download HD photos that have arrived")):
        q = hsub.add_parser(nm, help=hlp)
        q.add_argument("--from", dest="date_from", metavar="DATE", help="photos taken on or after this day")
        q.add_argument("--to", dest="date_to", metavar="DATE", help="photos taken on or before this day")
        q.add_argument("--camera", action="append", metavar="ID or NAME", help="limit to cameras (repeatable)")
        q.add_argument("--photo-id", action="append", metavar="ID",
                       help="a photo: the full photo ID from manifest.csv, or the camera file number "
                            "(e.g. W1000521) together with exactly one --camera (repeatable)")
        q.add_argument("--limit", type=int, help="at most N photos (newest first)")
        q.add_argument("--tag", action="append", metavar="NAME", help="only photos with this tag (repeatable)")
        q.add_argument("--untagged", action="store_true", help="only photos with no tag")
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
            q.add_argument("--exif", action="store_true", help="write time, camera name and map pin into EXIF")
            q.add_argument("--dry-run", action="store_true", help="list what would be downloaded")

    p = sub.add_parser("status", help="battery, signal, SD card and last check-in for every camera")
    p.add_argument("--camera", action="append", metavar="ID or NAME", help="camera (repeatable); default all")
    p.add_argument("--battery-warn", type=float, default=20, metavar="PCT", help="warn below this battery %% (20)")
    p.add_argument("--sd-warn", type=float, default=90, metavar="PCT", help="warn at this SD card %% full (90)")
    p.add_argument("--stale-hours", type=float, default=26, metavar="H", help="warn after H hours without check-in (26)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--fail-on-warn", action="store_true", help="exit with code 4 if there are warnings")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("usage", help="plan allowance used, and photos per camera this cycle and recently")
    p.add_argument("--camera", action="append", metavar="ID or NAME", help="camera (repeatable); default all")
    p.add_argument("--days", type=int, metavar="N", help="also count uploads in the last N days (default 1, 7, 30)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(fn=cmd_usage)

    p = sub.add_parser("export", help="export photo details and weather to CSV or JSON (no downloading)")
    selectors(p, ids=False)
    p.add_argument("--out", metavar="FILE", help="file to write (default reveal-export_<time>.csv)")
    p.add_argument("--format", choices=["csv", "json"], help="default: from --out, else csv")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("exif", help="write EXIF (time, camera, map pin) into photos already downloaded")
    p.add_argument("folder", help="folder to scan for manifest.csv files, e.g. your photos folder")
    p.add_argument("--no-gps", action="store_true", help="don't add the camera's map pin")
    p.add_argument("--dry-run", action="store_true", help="count the photos without changing them")
    p.set_defaults(fn=cmd_exif)

    p = sub.add_parser("tags", help="list the photo tags in your account")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_tags)

    p = sub.add_parser("tag", help="set or clear the tag on photos")
    tsub = p.add_subparsers(dest="tag_cmd", required=True)
    q = tsub.add_parser("set", help='tag photos, e.g. tag set Buck --camera "North Ridge" --photo-id W1000262')
    q.add_argument("tag_name", metavar="TAG")
    selectors(q)
    q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
    q.set_defaults(fn=cmd_tag_set, clear=False)
    q = tsub.add_parser("clear", help="remove the tag from photos")
    selectors(q)
    q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
    q.set_defaults(fn=cmd_tag_set, clear=True, tag_name=None)

    p = sub.add_parser("gallery", help="list, create and fill galleries (photo albums)")
    gsub = p.add_subparsers(dest="gallery_cmd", required=True)
    q = gsub.add_parser("list", help="list galleries")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_gallery_list)
    q = gsub.add_parser("create", help="create a gallery")
    q.add_argument("name")
    q.set_defaults(fn=cmd_gallery_create)
    q = gsub.add_parser("rename", help="rename a gallery")
    q.add_argument("name")
    q.add_argument("new_name")
    q.add_argument("-y", "--yes", action="store_true")
    q.set_defaults(fn=cmd_gallery_rename)
    q = gsub.add_parser("delete", help="delete a gallery (its photos are kept)")
    q.add_argument("name")
    q.add_argument("-y", "--yes", action="store_true")
    q.set_defaults(fn=cmd_gallery_delete)
    for nm, fn, hlp in (("add", cmd_gallery_add, 'add photos, e.g. gallery add "Bucks 2026" --tag Buck'),
                        ("remove", cmd_gallery_remove, "remove photos from a gallery")):
        q = gsub.add_parser(nm, help=hlp)
        q.add_argument("name", help="gallery name")
        selectors(q)
        q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
        q.set_defaults(fn=fn)
    q = gsub.add_parser("download", help="download a gallery's photos to <out>/Galleries/<name>/")
    q.add_argument("name")
    q.add_argument("--out", default="reveal-photos", help="base folder (default ./reveal-photos)")
    q.add_argument("--exif", action="store_true", help="write time, camera name and map pin into EXIF")
    q.add_argument("--dry-run", action="store_true")
    q.set_defaults(fn=cmd_gallery_download)

    p = sub.add_parser("video", help="list, request and download videos")
    vsub = p.add_subparsers(dest="video_cmd", required=True)
    q = vsub.add_parser("list", help="list videos")
    selectors(q, ids=False, tags=False)
    q.set_defaults(fn=cmd_video_list)
    q = vsub.add_parser("download", help="download videos to <out>/Videos/<camera>/")
    selectors(q, ids=False, tags=False)
    q.add_argument("--out", default="reveal-photos", help="base folder (default ./reveal-photos)")
    q.add_argument("--again", action="store_true", help="re-download videos already downloaded")
    q.add_argument("--dry-run", action="store_true")
    q.set_defaults(fn=cmd_video_download)
    q = vsub.add_parser("request", help="ask cameras to record/upload video clips for photos")
    selectors(q)
    q.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
    q.set_defaults(fn=cmd_video_request)

    p = sub.add_parser("config", help="show or create the config file with your defaults")
    csub = p.add_subparsers(dest="config_cmd", required=True)
    csub.add_parser("show", help="show the config file location and values").set_defaults(fn=cmd_config_show)
    q = csub.add_parser("init", help="write a commented template config file")
    q.add_argument("--force", action="store_true", help="overwrite an existing file")
    q.set_defaults(fn=cmd_config_init)

    p = sub.add_parser("service", help="pause or resume cameras' service (Camera Actions in the app)")
    vs = p.add_subparsers(dest="service_cmd", required=True)
    q = vs.add_parser("show", help="each camera's service state and billing cycle")
    q.add_argument("--camera", action="append", metavar="ID or NAME", help="camera (repeatable); default all")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_service)
    for name, hlp in (("pause", "pause service at the end of the billing cycle"),
                      ("resume", "undo a pending pause, or restart a paused camera (may charge your card)")):
        q = vs.add_parser(name, help=hlp)
        q.add_argument("--camera", action="append", metavar="ID or NAME", help="camera (repeatable)")
        q.add_argument("--all", action="store_true", help="every camera on the account")
        q.add_argument("--dry-run", action="store_true", help="show what would happen; send nothing")
        q.add_argument("-y", "--yes", action="store_true", help="skip typing the camera name to confirm")
        q.set_defaults(fn=cmd_service)
    p = sub.add_parser("plan", help="your subscription, balance, and current plan and add-on prices (read-only)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_plan)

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
    q = ssub.add_parser("compare", help="show which settings differ between cameras")
    q.add_argument("--camera", action="append", metavar="ID or NAME", help="cameras to compare (repeatable); default all")
    q.add_argument("--all", action="store_true", help="also list the settings that are the same everywhere")
    q.add_argument("--csv", metavar="FILE", help="also write every setting for every camera to a CSV")
    q.set_defaults(fn=cmd_settings_compare)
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
    a.sub_cmd = next((getattr(a, d) for d in ("hd_cmd", "loc_cmd", "settings_cmd", "tag_cmd", "gallery_cmd",
                                               "video_cmd", "config_cmd") if getattr(a, d, None)), None)
    if not a.no_config and a.cmd != "config":
        apply_config(a, load_config())
    a.client = a.client or "web"
    Client.client = a.client
    if a.ua:
        Client.mobile_ua = a.ua
    try:
        a.fn(a)
    except requests.HTTPError as e:
        sys.exit(f"API error: {e.response.status_code} {e.response.text[:300]}")
    except KeyboardInterrupt:
        sys.exit("\nInterrupted. Re-running the same command skips anything already done "
                 "(for download, add --resume).")


if __name__ == "__main__":
    main()
