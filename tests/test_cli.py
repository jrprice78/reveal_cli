"""End-to-end tests of the reveal CLI against the fake API in fake_reveal.py."""
import csv
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

import reveal

NR, CC = "860000000000001", "860000000000002"


# ------------------------------------------------------------------- basics
def test_version(run):
    code, out = run("--version")
    assert code == 0 and out.strip() == f"reveal {reveal.__version__}"


def test_cameras(api, run):
    code, out = run("cameras")
    assert code == 0 and "North Ridge" in out and "2 camera(s)" in out


@pytest.mark.parametrize("text,days_ago", [("today", 0), ("yesterday", 1), ("7d", 7), ("2w", 14),
                                           ("3 days ago", 3), ("last-week", 7)])
def test_relative_dates(text, days_ago):
    d = reveal.local_day(text)
    assert d.date() == date.today() - timedelta(days=days_ago)
    assert (reveal.local_day(text, end=True) - d).days == 1


def test_bad_date():
    with pytest.raises(SystemExit) as e:
        reveal.local_day("next tuesday")
    assert "Can't read the date" in str(e.value)


# ----------------------------------------------------------------- download
def test_download_new_is_incremental(api, run, tmp_path):
    out_dir = tmp_path / "photos"
    code, out = run("download", "--new", "--from", "2026-11-25", "--out", str(out_dir))
    assert code == 0
    first = sorted(out_dir.rglob("*.JPG"))
    assert first and all("2026-11-2" in p.name for p in first)
    code, out = run("download", "--new", "--out", str(out_dir))
    assert code == 0 and "No new photos" in out
    assert sorted(out_dir.rglob("*.JPG")) == first


def test_download_tag_weather_exif(api, run, tmp_path):
    piexif = pytest.importorskip("piexif")
    out_dir = tmp_path / "photos"
    code, out = run("download", "--from", "2026-11-20", "--tag", "Buck", "--with-weather", "--exif",
                    "--out", str(out_dir))
    assert code == 0, out
    man = next(out_dir.glob("*/manifest.csv"))
    rows = list(csv.DictReader(open(man)))
    assert rows and {"temperature", "moon_phase"} <= set(rows[0])
    buck_ids = {p["photoId"] for p in api.photos.values() if p["tagIds"]}
    assert {r["photo_id"] for r in rows} <= buck_ids
    f = next(out_dir.rglob("*.JPG"))
    ex = piexif.load(str(f))
    assert ex["Exif"][piexif.ExifIFD.DateTimeOriginal]
    assert ex["0th"][piexif.ImageIFD.Make] == b"Tactacam"


# ----------------------------------------------------------------------- HD
def test_hd_bare_file_number_needs_camera(api, run):
    code, out = run("hd", "request", "--photo-id", "W1000003", "-y")
    assert code != 0 and "exactly one --camera" in out


def test_hd_request_and_download(api, run, tmp_path):
    code, out = run("hd", "request", "--camera", "North Ridge", "--photo-id", "W1000003", "-y")
    assert code == 0 and "1 HD request(s) accepted" in out
    code, out = run("hd", "download", "--out", str(tmp_path))
    assert code == 0, out
    files = list((tmp_path / "HD" / "North Ridge").glob("*_W1000003.JPG"))
    assert len(files) == 1


def test_hd_ids_file_reports_unmatched(api, run, tmp_path):
    ids = tmp_path / "ids.csv"
    ids.write_text("camera,photo_id\nNorth Ridge,W1000001\nCreek Crossing,W1000002\nNo Such Cam,W1000003\n")
    code, out = run("hd", "request", "--ids-file", str(ids), "--yes")
    assert code == 3 and "2 HD request(s) accepted" in out and "No Such Cam" in out


# ----------------------------------------------------------------- settings
def test_settings_set_and_compare(api, run):
    code, out = run("settings", "compare")
    assert code == 0 and "Flash Power" in out and "Night Mode" not in out
    code, out = run("settings", "set", "--camera", "Creek Crossing", "Flash Power=High", "-y")
    assert code == 0 and "saved" in out
    code, out = run("settings", "compare")
    assert "same values for all" in out


def test_settings_risky_needs_force(api, run):
    code, out = run("settings", "set", "--all", "FTP=OFF", "-y")
    assert code != 0 and "--force" in out


def test_settings_compare_csv(api, run, tmp_path):
    f = tmp_path / "grid.csv"
    code, _ = run("settings", "compare", "--csv", str(f))
    rows = list(csv.reader(open(f)))
    assert code == 0 and rows[0] == ["setting", "North Ridge", "Creek Crossing"]


# ----------------------------------------------------------------- location
def test_location_export_edit_import(api, run, tmp_path):
    f = tmp_path / "pins.csv"
    assert run("location", "export", "--out", str(f))[0] == 0
    rows = list(csv.DictReader(open(f)))
    for r in rows:
        if r["camera"] == "Creek Crossing":
            r["latitude"], r["longitude"] = "45.12400", "-90.12000"
    with open(f, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    code, out = run("location", "import", str(f), "-y")
    assert code == 0 and api.cameras[CC]["gps"]["latitude"] == "45.12400"
    code, out = run("location", "import", str(f), "-y")
    assert "Nothing to change" in out


def test_location_far_pin_refused(api, run):
    code, out = run("location", "set", "--camera", "North Ridge", "--at", "45.12345, 90.12345", "-y")  # no minus
    assert code != 0 and "25 miles" in out
    code, out = run("location", "set", "--camera", "North Ridge", "--at", "-90.12345, 45.12345", "-y")  # swapped
    assert code != 0 and "not a valid location" in out


# ------------------------------------------------------------------- delete
def test_delete_preview_changes_nothing(api, run):
    before = len(api.photos)
    code, out = run("delete", "--older-than", "5")
    assert code == 0 and "Preview only" in out and len(api.photos) == before


def test_delete_batch(api, run):
    before = len(api.photos)
    code, out = run("delete", "--older-than", "5")
    n = int(out.split(" photo(s) would be deleted")[0].split()[-1])
    code, out = run("delete", "--older-than", "5", "--yes-delete", "--confirm-count", str(n))
    assert code == 0 and len(api.photos) == before - n
    assert any(c[1] == "photos/batchDelete" for c in api.calls)


def test_delete_falls_back_when_batch_refused(api, run):
    api.batch_delete_supported = False
    code, out = run("delete", "--older-than", "5")
    n = int(out.split(" photo(s) would be deleted")[0].split()[-1])
    before = len(api.photos)
    code, out = run("delete", "--older-than", "5", "--yes-delete", "--confirm-count", str(n))
    assert code == 0 and "one at a time" in out and len(api.photos) == before - n


def test_delete_needs_a_range(api, run):
    code, out = run("delete", "--yes-delete")
    assert code != 0 and len(api.photos) == 60


# ------------------------------------------------------- status/usage/export
def test_status_warnings(api, run):
    code, out = run("status", "--fail-on-warn")
    assert code == 4 and "battery 12%" in out and "no check-in" in out


def test_usage(api, run):
    code, out = run("usage", "--json")
    data, _ = json.JSONDecoder().raw_decode(out[out.index("{"):])
    rows = data["cameras"]
    nr = next(r for r in rows if r["camera"] == "North Ridge")
    plan = data["plans"][0]
    assert plan["plan"] == "intermediate" and plan["used"] == 1234 and plan["allowance"] == 1000
    assert "someone@example.com" not in out and "Example Rd" not in out
    assert code == 0 and nr["plan"] == "intermediate" and nr["reveal_photos"] == 20
    assert set(nr) >= {"uploaded_last_1d", "uploaded_last_7d", "uploaded_last_30d"}
    start = reveal.cycle_start(plan["resets"], "month").timestamp() * 1000
    want = sum(1 for p in api.photos.values() if p["cameraId"] == NR and p["createdTimestamp"] >= start)
    assert nr["uploaded_this_cycle"] == want and nr["pct_of_plan"] == round(want * 100 / 1000, 1)


def test_cycle_start_month_end():
    assert reveal.cycle_start("2026-03-31T00:00:00+00:00", "month").strftime("%Y-%m-%d") == "2026-02-28"
    assert reveal.cycle_start("2026-01-15T00:00:00+00:00", "month").strftime("%Y-%m-%d") == "2025-12-15"
    assert reveal.cycle_start("2026-01-15T00:00:00+00:00", "year").strftime("%Y-%m-%d") == "2025-01-15"


def test_usage_plan_line(api, run):
    code, out = run("usage")
    assert code == 0 and "Intermediate plan (monthly, 2 camera(s)): 1,234 of 1,000 photos used" in out
    assert "resets" in out and "someone@example.com" not in out
    assert "% of plan" in out and "Since " in out
    row = next(l for l in out.splitlines() if l.startswith("North Ridge"))
    assert row.split()[5].endswith("%")


def test_export_fills_tags(api, run, tmp_path):
    f = tmp_path / "x.csv"
    code, _ = run("export", "--from", "2026-11-01", "--out", str(f))
    rows = list(csv.DictReader(open(f)))
    assert code == 0 and any(r["tags"] == "Buck" for r in rows)


# --------------------------------------------------------------------- tags
def test_tag_set_and_clear(api, run):
    pid = next(p for p in api.photos.values() if p["cameraId"] == NR and not p["tagIds"])["photoId"]
    fn = api.photos[pid]["filename"]
    assert run("tag", "set", "Doe", "--camera", "North Ridge", "--photo-id", fn, "-y")[0] == 0
    assert api.photos[pid]["tagIds"] == ["tag_doe"]
    code, out = run("tag", "clear", "--camera", "North Ridge", "--photo-id", fn, "-y")
    assert code == 0 and api.photos[pid]["tagIds"] == []


# ---------------------------------------------------------------- galleries
def test_gallery_flow(api, run, tmp_path):
    assert run("gallery", "create", "CLI Test")[0] == 0
    code, out = run("gallery", "add", "CLI Test", "--camera", "North Ridge", "--limit", "3", "-y")
    assert code == 0 and "Confirmed 3 of 3" in out
    code, out = run("gallery", "add", "CLI Test", "--camera", "North Ridge", "--limit", "3", "-y")
    assert "already in the gallery" in out
    code, out = run("gallery", "remove", "CLI Test", "--camera", "North Ridge", "--limit", "1", "-y")
    assert "Confirmed 1 of 1" in out
    api.gallery_lag_calls = 2
    code, out = run("gallery", "download", "CLI Test", "--out", str(tmp_path))
    assert code == 0 and len(list((tmp_path / "Galleries" / "CLI Test").rglob("*.JPG"))) == 2
    assert run("gallery", "rename", "CLI Test", "CLI Test 2", "-y")[0] == 0
    assert run("gallery", "delete", "CLI Test 2", "-y")[0] == 0 and not api.galleries


def test_gallery_add_by_tag(api, run):
    run("gallery", "create", "Bucks")
    code, out = run("gallery", "add", "Bucks", "--tag", "Buck", "-y")
    n = sum(1 for p in api.photos.values() if p["tagIds"])
    assert code == 0 and f"Confirmed {n} of {n}" in out


# ------------------------------------------------------------------- videos
def test_video_download(api, run, tmp_path):
    api.videos = [{"videoId": f"v{i}", "cameraId": NR, "filename": f"V{i}", "videoTimestamp": "11282026080000",
                   "videoUrl": f"https://s3.example/v{i}.MP4?sig=1"} for i in range(3)]
    code, out = run("video", "download", "--out", str(tmp_path))
    assert code == 0 and len(list((tmp_path / "Videos").rglob("*.MP4"))) == 3
    assert "No new videos" in run("video", "download", "--out", str(tmp_path))[1]


# ------------------------------------------------------------------- config
def test_config_defaults(api, run, tmp_path):
    reveal.CONFIG_FILE.write_text(f'client = "ios"\nphotos_dir = "{tmp_path / "cfg"}"\n')
    code, out = run("download", "--from", "2026-11-28", "--limit", "1")
    assert code == 0 and (tmp_path / "cfg").exists()
    code, out = run("--no-config", "download", "--from", "2026-11-28", "--limit", "1", "--out", str(tmp_path / "x"))
    assert code == 0 and (tmp_path / "x").exists()


def test_usage_skips_hd_copies(api, run):
    def nr_cycle():
        code, out = run("usage", "--json")
        data, _ = json.JSONDecoder().raw_decode(out[out.index("{"):])
        return next(r for r in data["cameras"] if r["camera"] == "North Ridge")
    before = nr_cycle()
    src = max((p for p in api.photos.values() if p["cameraId"] == NR), key=lambda p: p["createdTimestamp"])
    api.photos["hd-" + src["photoId"]] = dict(src, photoId="hd-" + src["photoId"], photoType="hdPhoto",
                                              createdTimestamp=src["createdTimestamp"] + 60000)
    after = nr_cycle()
    assert after["uploaded_this_cycle"] == before["uploaded_this_cycle"]
    assert after["uploaded_last_1d"] == before["uploaded_last_1d"]


def test_usage_total_pct_from_total(api, run):
    code, out = run("usage", "--json")
    data, _ = json.JSONDecoder().raw_decode(out[out.index("{"):])
    total = sum(r["uploaded_this_cycle"] for r in data["cameras"])
    code, out = run("usage")
    line = next(l for l in out.splitlines() if l.startswith("All cameras"))
    assert f"{total * 100 / 1000:.1f}%" in line


def test_signal_scale():
    assert reveal.signal_info(4, "R2.3") == (100, "Very strong")
    assert reveal.signal_info(3, "R2.2") == (75, "Strong")
    assert reveal.signal_info(2, "R3") == (50, "Moderate")
    assert reveal.signal_info(0, "R2.2") == (0, "Weak")
    assert reveal.signal_info(5, "R1") == (100, "Very strong")
    assert reveal.signal_info(4, "R1.1") == (80, "Very strong")
    assert reveal.signal_info(None, "R2") == (None, None)


def test_status_shows_signal_percent(api, run):
    code, out = run("status")
    nr = next(l for l in out.splitlines() if l.startswith("North Ridge"))
    assert "75% Strong" in nr


def test_exif_rewrites_hd_original_with_bad_tag_type(tmp_path):
    import base64
    from datetime import datetime, timezone
    import piexif
    from fake_reveal import SMALL_JPEG_B64
    f = tmp_path / "hd.jpg"
    f.write_bytes(base64.b64decode(SMALL_JPEG_B64))
    zoom = piexif.TAGS["Exif"][piexif.ExifIFD.DigitalZoomRatio]
    real_type = zoom["type"]
    zoom["type"] = 3  # write DigitalZoomRatio as a whole number, like the camera's HD originals
    try:
        bad = piexif.dump({"0th": {}, "Exif": {piexif.ExifIFD.DigitalZoomRatio: 1,
                                               piexif.ExifIFD.ExposureTime: (1, 250)},
                           "GPS": {}, "1st": {}, "thumbnail": None})
    finally:
        zoom["type"] = real_type
    piexif.insert(bad, str(f))
    assert reveal.write_exif(f, datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc), "North Ridge", "R2.3",
                             (45.12345, -90.12345))
    ex = piexif.load(str(f))
    assert ex["Exif"][piexif.ExifIFD.DigitalZoomRatio] == (1, 1)
    assert ex["Exif"][piexif.ExifIFD.ExposureTime] == (1, 250)
    assert ex["Exif"][piexif.ExifIFD.DateTimeOriginal]
    assert ex["0th"][piexif.ImageIFD.ImageDescription] == b"North Ridge"
    assert ex["GPS"][piexif.GPSIFD.GPSLatitudeRef] == b"N"


def test_settings_export_null_roundtrip(api, run, tmp_path):
    f = tmp_path / "profile.txt"
    code, _ = run("--client", "ios", "settings", "export", "--camera", "North Ridge", "--out", str(f))
    text = f.read_text()
    assert code == 0 and "\nSend Time1=" not in text and "# Send Time1=" in text and "reveal settings set" in text
    old = tmp_path / "old.txt"  # files exported by 0.3.5 and earlier contain "Send Time1=null"
    old.write_text("Flash Power=Low\nSend Time1=null\n")
    code, out = run("settings", "set", "--file", str(old), "--all", "--yes")
    assert code == 0 and "Skipping Send Time1" in out and "Can't apply" not in out
    assert all(next(i for i in c["settings"] if i["option"] == "Flash Power")["function"] == "Low"
               for c in api.cameras.values())


# ------------------------------------------------------------------ service
def test_service_pause_and_resume(api, run, monkeypatch):
    cam = api.cameras[NR]
    code, out = run("service", "pause", "--camera", "North Ridge", "--dry-run")
    assert code == 0 and "Dry run" in out and not cam.get("pendingCancellation")
    monkeypatch.setattr("builtins.input", lambda *_: "wrong name")
    code, out = run("service", "pause", "--camera", "North Ridge")
    assert code != 0 and not cam.get("pendingCancellation")
    monkeypatch.setattr("builtins.input", lambda *_: "North Ridge")
    code, out = run("service", "pause", "--camera", "North Ridge")
    assert code == 0 and cam["pendingCancellation"] is True and "pause pending" in out
    code, out = run("status")
    assert "service pause pending" in out
    code, out = run("service", "pause", "--camera", "North Ridge", "--yes")
    assert "already pause pending" in out
    code, out = run("service", "resume", "--camera", "North Ridge", "--yes")
    assert code == 0 and cam["pendingCancellation"] is False and "no charge" in out


def test_service_needs_camera(api, run):
    code, out = run("service", "pause", "--yes")
    assert code != 0 and not any(c.get("pendingCancellation") for c in api.cameras.values())


def test_plan_show(api, run):
    code, out = run("plan")
    assert code == 0 and "Camera slots: intermediate 2" in out and "Intermediate" in out and "$8 / $7.5" in out
    assert "someone@example.com" not in out and "sub_FAKE" not in out
    assert "sub_XTRA" not in out and "cus_FAKE" not in out
    xtra = next(l for l in out.splitlines() if l.strip().startswith("Xtra"))
    assert "active" in xtra and "3+ cameras" in xtra
    assert "Overage protection   off" in out and "HD photos used       3" in out


def test_service_pause_resume_all(api, run, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "pause 1 camera")
    code, out = run("service", "pause", "--all")
    assert code != 0 and not any(c.get("pendingCancellation") for c in api.cameras.values())
    monkeypatch.setattr("builtins.input", lambda *_: "pause 2 cameras")
    code, out = run("service", "pause", "--all")
    assert code == 0 and all(c["pendingCancellation"] for c in api.cameras.values())
    monkeypatch.setattr("builtins.input", lambda *_: "resume 2 cameras")
    code, out = run("service", "resume", "--all")
    assert code == 0 and not any(c["pendingCancellation"] for c in api.cameras.values())
    code, out = run("service", "pause", "--all", "--camera", "North Ridge", "--yes")
    assert code != 0
