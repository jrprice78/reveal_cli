# reveal_cli

An unofficial, source-available command-line tool for **Tactacam Reveal** cellular trail cameras. Bulk-download photos and videos by date range or incrementally, request HD originals, check every camera's battery, signal and recent activity, compare settings across cameras, tag photos and fill galleries, export photo and weather data, write EXIF into your photos, change camera settings across many cameras at once, set map pins, and clean up old photos, all from one Python script.

> [!WARNING]
> **Disclaimer: unofficial, unaffiliated, use at your own risk.**
>
> - This project is **not made, endorsed, sponsored or supported by Tactacam**. "Tactacam" and "Reveal" are trademarks of their respective owner and are used here only to describe what the tool works with.
> - It talks to the **private, undocumented API** that the Reveal iPhone app and the account.revealcellcam.com portal use. That API can change at any time without notice, which may break this tool or make it behave unexpectedly.
> - **You are responsible for how you use it.** Use it only with your own account and cameras, and review Tactacam's terms of service before using it. Automated access may be restricted by those terms.
> - Some commands **change your cameras or delete photos from the cloud**. They preview first and ask before sending anything, but deletions can't be undone, and a wrong setting can stop a camera from capturing or sending photos until you fix it.
> - The software is provided **"as is", without warranty of any kind**, under the [PolyForm Noncommercial License 1.0.0](LICENSE.md). The authors are not liable for any lost photos, changed settings, data charges, plan charges, account actions or other damage arising from its use.

---

A printable version of this guide is in [docs/Reveal-CLI-User-Manual.pdf](docs/Reveal-CLI-User-Manual.pdf). It's built from this README with `tools/build_manual.py`, so the two always match.

## Contents

1. [Requirements and setup](#1-requirements-and-setup)
2. [How commands are written](#2-how-commands-are-written)
3. [Signing in](#3-signing-in)
4. [Cameras and status](#4-cameras-and-status)
5. [Downloading photos](#5-downloading-photos)
6. [HD photos](#6-hd-photos)
7. [Videos](#7-videos)
8. [Tags and galleries](#8-tags-and-galleries)
9. [Camera settings](#9-camera-settings)
10. [Map pins](#10-map-pins)
11. [Deleting photos](#11-deleting-photos)
12. [Troubleshooting tools](#12-troubleshooting-tools)
13. [Your defaults: the config file](#13-your-defaults-the-config-file)
14. [Running on a schedule](#14-running-on-a-schedule)
15. [Files the tool creates](#15-files-the-tool-creates)
16. [Troubleshooting](#16-troubleshooting)

---

## 1. Requirements and setup

- Python 3.9 or newer (macOS, Linux or Windows)
- A Tactacam Reveal account with at least one camera

### Install (recommended)

[pipx](https://pipx.pypa.io) installs the tool in its own environment and gives you a `reveal` command:

```bash
pipx install git+https://github.com/jrprice78/reveal_cli.git
reveal --help

# later, to update
pipx upgrade reveal-cli
reveal --version
```

The examples below use `reveal ...`. If you run the script directly instead, use `python reveal.py ...`.

### Install from a copy of the repository

```bash
git clone https://github.com/jrprice78/reveal_cli.git
cd reveal_cli
python3 -m venv reveal-env
reveal-env/bin/pip install .                       # Windows: reveal-env\Scripts\pip install .
reveal-env/bin/reveal --help
```

Or, without installing, use `reveal-env/bin/pip install -r requirements.txt` and run `python reveal.py ...`.

Dependencies: `requests`, `pycognito`, `piexif` (for EXIF), and `tomli` on Python older than 3.11.

> `ModuleNotFoundError: No module named 'requests'` means the command ran under a Python without the packages. Use the `reveal` command from pipx, or the environment's own Python.

---

## 2. How commands are written

Options for the whole tool go **before** the command name; options for the command go after it.

```
reveal [--client ios] <command> [options]
```

### Global options

| Option | What it does |
|---|---|
| `--client ios` | Identify as the Reveal iPhone app. Recommended for everything. Most commands that read or change camera data always use it. |
| `--client web` | Identify as the web portal (the default). |
| `--ua STRING` | Override the iPhone app identifier. Only needed if the server starts rejecting the built-in one (captured from Reveal 5.12.1). Also settable with the `REVEAL_MOBILE_UA` environment variable. |
| `--no-config` | Ignore your config file for this run (see section 13). |
| `--version` | Show the installed version and exit. |
| `-h`, `--help` | Help for any command, e.g. `reveal hd request --help`. |

### Picking cameras

Camera IDs and names come from the `cameras` command. Most commands take `--camera`, which you can repeat.

- **status, settings, hd, video, tag, gallery, export, location** and **delete** accept an ID, a full name, or a unique part of a name (`--camera "North Ridge"` or `--camera ridge`). If a name matches more than one camera, the command stops and lists them instead of guessing.
- **download, motion, inspect, rename** and **snap** need the camera ID.

### Dates and photo IDs

Dates are whole days in your computer's local time. Write them as `YYYY-MM-DD` (`2026-11-20`), `today`, `yesterday`, or a number of days or weeks ago: `7d`, `2w`, `3 days`. `--from` and `--to` include the day you give, and refer to when a photo was **taken**.

```bash
reveal download --from 7d                     # the last week
reveal export --from 2w --to yesterday --out recent.csv
```

Each camera numbers its own photos (W1000308, W1000309, ...), so the same number appears on many cameras. The **full photo ID**, such as `860000000000001-100-2-11252026105648-W1000308.JPG`, is unique and is what `manifest.csv` records.

---

## 3. Signing in

### `login`

Signs in and saves the session so later commands don't ask again. You're prompted for your password; it is never stored.

```bash
reveal login --email you@example.com
```

| Option | What it does |
|---|---|
| `--email EMAIL` | Your Reveal account email. If left out, you're asked for it. |

The session renews itself. Eventually the server requires a fresh sign-in; commands then stop with *Session expired* and you run `login` again. Each computer needs its own login.

### `logout`

Deletes the saved session from this computer.

```bash
reveal logout
```

---

## 4. Cameras and status

### `cameras`

Lists your cameras with their IDs and names.

```bash
reveal --client ios cameras
```

| Option | What it does |
|---|---|
| `--json` | Print everything the server returns for each camera (status, battery, signal, firmware, settings and more). |

### `status`

One line per camera with battery, signal, how full the SD card is, the last check-in and firmware, plus warnings.

```bash
reveal status
reveal status --json --fail-on-warn        # for scripts: exit code 4 if anything needs attention
```

```
Camera                  Battery Signal             SD used  Last check-in            Firmware
North Ridge                 85%  75% Strong            90%  2026-11-29 13:28 (3h)    2.3.17   ! SD card 90% full
Creek Crossing              12%  25% Weak              97%  2026-11-28 00:28 (40h)   ?        ! battery 12%; SD card 97% full; no check-in for 40 h
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to show (repeatable). Default: all. |
| `--battery-warn PCT` | Warn below this battery percentage. Default: 20. |
| `--sd-warn PCT` | Warn when the SD card is this full. Default: 90. |
| `--stale-hours H` | Warn when a camera hasn't checked in for H hours. Default: 26. |
| `--json` | Machine-readable output. |
| `--fail-on-warn` | Exit with code 4 if there are any warnings. |

A camera whose service is paused or set to pause (see `service`) gets a warning too. Battery and SD card values are as the camera reports them. Signal is shown the way the web portal shows it: Reveal 2.0 and newer cameras report 0-4 (0-1 Weak, 2 Moderate, 3 Strong, 4 Very strong), and first-generation (R1) cameras report 1-5 (4-5 Very strong). The % is the value as a share of the model's top value. `--json` also has the raw `signal` number.

### `usage`

Your plan's shared photo allowance, as the app's Account settings → Plan screen shows it, then how many photos each camera uploaded since the plan last renewed, its % of the plan, and its recent uploads.

```bash
reveal usage
reveal usage --days 14 --camera "North Ridge"
reveal usage --json
```

```
Intermediate plan (monthly, 10 camera(s)): 1,234 of 5,000 photos used (24.7%), resets 2026-12-15 (16 days)

Camera                 Plan          Billing  Since 11-17 % of plan  Last 1d  Last 7d Last 30d
North Ridge            intermediate  month          412      8.2%        2       17       30
...
```

The allowance is the plan's per-camera photos multiplied by the number of cameras on it (for example 500 × 10 = 5,000 on the intermediate plan), plus any extra from add-ons or overage protection, and it resets at the end of each billing cycle. Pro plans show as unlimited. "Since MM-DD" counts photos uploaded since the plan last renewed (the date shown); it and the "Last Nd" columns are photos the camera uploaded in that period, counted by the tool from the photos still in your account. HD copies are left out, since they don't use the plan's allowance. "% of plan" is the cycle count as a share of the plan's whole allowance. Deleted photos still count against the plan, so the plan line can be higher than the cameras' total; otherwise the two should match. Reveal's own per-camera counter (`usage.photos`, meaning undocumented) is in `--json` as `reveal_photos`.

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to list (repeatable). The plan line always covers the whole plan. Default: all. |
| `--days N` | Also count uploads in the last N days. |
| `--json` | Machine-readable output, with `plans` and `cameras` sections. |

Only the plan fields are read from your account record, which also holds personal details.

### `plan`

Read-only: your subscription (status, camera slots, current billing cycle, photo allowance), the add-ons on your account (Xtra and its tier, overage protection, Live View cameras, accessories, and Reveal's HD photo and video counters), your account balance, and Reveal's current plan and add-on prices. Payment details and other personal fields in the account record are never printed.

```bash
reveal plan
reveal plan --json
```

Changing or cancelling a plan isn't supported yet; do that in the app.

### `service`

Pause and resume cameras' service, the same as **Camera Actions → Pause Camera Service** in the app.

```bash
reveal service show
reveal service pause --camera "Behind Shed (1)" --dry-run
reveal service pause --camera "Behind Shed (1)"
reveal service resume --camera "Behind Shed (1)"
reveal service pause --all --dry-run
reveal service pause --all
reveal service resume --all
```

- **Pause** doesn't stop the camera right away. It's marked to stop at the end of the current billing cycle and keeps sending photos until then. `service show` and `status` show it as `pause pending`.
- **Resume** before the cycle ends just cancels the pending pause, with no charge. After the cycle has ended and the camera is `paused`, resume restarts its service on the same plan, which may charge your card. If Reveal needs a payment confirmation, finish it in the app.

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Camera to pause or resume (repeatable). |
| `--all` | Every camera on the account. Cameras already in the requested state are skipped. |
| `--dry-run` | Show what would happen; send nothing. |
| `-y`, `--yes` | Skip the confirmation (typing the camera names, or a phrase like `pause 10 cameras` with `--all`). |

Cancelling a camera's service (**Cancel Camera Service**) isn't supported yet.

### `rename`

Renames a camera, after showing the old and new name.

```bash
reveal --client ios rename 860000000000001 "Creek Crossing"
```

| Option | What it does |
|---|---|
| `camera_id` | The camera's ID. |
| `new_name` | The new name (quote it if it has spaces). |
| `-y`, `--yes` | Skip the confirmation question. |

> `rename` uses a request found in the web portal's code that hasn't been confirmed against the app. If the name doesn't change, rename in the app instead.

### `snap`

Asks a camera for an on-demand photo, which arrives after its next connection. Depending on your plan this may use on-demand credits.

```bash
reveal --client ios snap 860000000000001
```

| Option | What it does |
|---|---|
| `camera_id` | The camera's ID. |
| `-y`, `--yes` | Skip the confirmation question. |

### `motion`

Turns motion detection on or off. Without `--camera` it applies to every camera.

```bash
reveal --client ios motion off --camera 860000000000001
reveal --client ios motion on
```

| Option | What it does |
|---|---|
| `on` \| `off` | Required: the new state. |
| `--camera ID` | Camera to change (repeatable). Default: all. |
| `-y`, `--yes` | Skip the confirmation question. |

---

## 5. Downloading photos

### `download`

Downloads photos. Each run creates a folder named for when it started, with one subfolder per camera. Runs that find nothing create nothing.

```
reveal-photos/
  2026-11-26_060100/                       <- when the pull started
    North Ridge/
      2026-11-25_075146_W1000521.JPG       <- time taken + camera file number
    Creek Crossing/
    manifest.csv                           <- every file in this pull, with full photo IDs
```

| Option | What it does |
|---|---|
| `--from YYYY-MM-DD` | Photos taken on or after this day. Default: no limit (all photos). |
| `--to YYYY-MM-DD` | Photos taken on or before this day. Default: today. |
| `--camera ID` | Only these cameras (repeatable, IDs only). Default: all. |
| `--out FOLDER` | Base folder. Default: `reveal-photos` in the current folder. |
| `--new` | Only photos **uploaded** since the last `--new` run into this `--out` folder. Made for scheduled runs; see below. |
| `--resume` | Continue the most recent pull folder instead of starting a new one, skipping files already there. |
| `--hd-only` | Only photos that already have an HD copy in the cloud. |
| `--standard` | Prefer the standard-size link when a photo has more than one. |
| `--workers N` | Parallel downloads. Default: 4. |
| `--limit N` | Stop after N photos (handy for a first test). |
| `--dry-run` | List what would be downloaded, without downloading. |
| `--tag NAME` | Only photos with this tag (repeatable). See section 8. |
| `--untagged` | Only photos with no tag. |
| `--with-weather` | Add weather columns to `manifest.csv` (temperature, wind, pressure, moon and sun phase). |
| `--exif` | Write the capture time, camera name and the camera's map pin into each photo's EXIF (see below). |

#### Examples

```bash
# Every photo from every camera
reveal --client ios download

# Preview, then a 10-photo test
reveal --client ios download --from 2026-11-01 --dry-run
reveal --client ios download --from 2026-11-01 --limit 10

# A date range from two cameras into a chosen folder
reveal --client ios download --from 2026-11-01 --to 2026-11-24 \
    --camera 860000000000001 --camera 860000000000002 --out ~/trailcam-photos

# Only bucks, with weather in the manifest and EXIF in the photos
reveal --client ios download --from 2026-11-01 --tag Buck --with-weather --exif

# Finish an interrupted pull
reveal --client ios download --resume
```

#### Incremental downloads with `--new`

`--new` remembers the newest upload it got (in a hidden `.reveal-state.json` inside `--out`) and next time fetches only photos uploaded after that.

- "New" means newly **uploaded**, not newly taken. Cameras send in batches, so a photo taken at 7 AM may arrive at noon; it is still picked up.
- Each run re-checks the last 6 hours of uploads for stragglers without downloading anything twice.
- Failed downloads are retried on the next run.
- The first `--new` run into a folder has no record yet: give `--from` to pick a start date, or it downloads everything.
- Delete `.reveal-state.json` to start over.
- Only one `--new` run into the same folder can run at a time.

```bash
reveal --client ios download --new --from 2026-11-23 --out ~/trailcam-photos
```

---

### Writing EXIF into photos

With `--exif` (on `download`, `hd download` and `gallery download`), each JPEG gets the time it was taken (with your time-zone offset), "Tactacam" and the camera's hardware version as make and model, the camera's name as the description, and the camera's map pin as GPS coordinates. Photo apps then sort by the real capture time and can show photos on a map. HD originals carry extra camera data in a form the EXIF library can't write back; for those the tool converts or drops the unreadable parts (the maker note and the small preview image) and keeps the rest, including the camera's exposure settings.

For photos you've already downloaded, `exif` adds the same data using the `manifest.csv` files in a folder:

```bash
reveal exif ~/trailcam-photos              # every pull, HD and gallery folder under it
reveal exif ~/trailcam-photos --no-gps     # leave out the map pin
reveal exif ~/trailcam-photos --dry-run    # just count
```

It rewrites every photo it finds, so running it again is safe.

It changes the files in place; the pictures themselves are untouched.

### `export`

Writes photo details to a CSV or JSON file without downloading the photos: camera, time taken, time uploaded, type, HD status, tags, battery, signal and the weather Reveal recorded with each photo. Good for spreadsheets and pattern analysis.

```bash
reveal export --from 2026-11-01 --out november.csv
reveal export --camera "North Ridge" --tag Buck --out bucks.json
```

| Option | What it does |
|---|---|
| `--from` / `--to` / `--camera` | Which photos. |
| `--tag NAME` / `--untagged` | Only photos with (or without) a tag. |
| `--limit N` | At most N photos, newest first. |
| `--out FILE` | File to write. Default: `reveal-export_<time>.csv`. |
| `--format csv\|json` | Default: from the file name, else CSV. |

Columns: `photo_id, filename, camera_id, camera_name, taken_local, uploaded_local, photo_type, hd_in_cloud, video_id, tags, battery, signal, temperature, temp_12h_min, temp_12h_max, weather, wind_direction, wind_degrees, wind_speed, wind_gust, pressure, pressure_tendency, moon_phase, sun_phase, weather_observed`. Weather values are as Reveal reports them, in your account's units.

---

## 6. HD photos

Cameras send a smaller version of each photo over cellular (about 1024×768). The full-resolution original stays on the camera's SD card until it is requested. Getting HD is two steps: **request** it, then **download** it after the camera's next check-in. How many HD requests you can make depends on your Reveal plan.

### `hd request`

Asks cameras to upload HD originals. Photos that already have HD are skipped. Requests are sent in batches of up to 25, the same request the app makes.

```bash
reveal hd request --camera "North Ridge" --photo-id W1000262
reveal hd request --photo-id 860000000000001-100-2-11252026105648-W1000308.JPG
reveal hd request --camera "Creek Crossing" --from 2026-11-25
reveal hd request --ids-file hd_requests.csv --yes
```

| Option | What it does |
|---|---|
| `--photo-id ID` | A full photo ID, or a camera file number (`W1000262`) together with exactly one `--camera`. File numbers repeat across cameras, so a bare number without a camera is refused. Repeatable. |
| `--ids-file CSV` | A list to request: columns `camera,photo_id`, one photo per line. `camera` can be a name or ID, and may be blank when `photo_id` is a full ID. |
| `--from` / `--to` | Photos taken in this date range. |
| `--camera ID or NAME` | Only these cameras (repeatable). |
| `--tag NAME` / `--untagged` | Only photos with (or without) a tag. |
| `--limit N` | At most N photos, newest first. |
| `-y`, `--yes` | Skip the confirmation question (for unattended runs). |

Afterwards it reports how many requests were accepted and lists any Reveal *discarded* (usually already requested or no longer on the camera) or *refused*. Lines in an ids file that can't be matched are listed and skipped while the rest are still sent; the command then exits with code 3.

Example ids file:

```csv
camera,photo_id
North Ridge,W1000262
North Ridge,W1000264
Creek Crossing,W1000318
,860000000000001-100-2-11252026105648-W1000308.JPG
```

### `hd download`

Downloads HD originals that have arrived, into a fixed layout that mirrors the regular download so each HD file can be matched to its original by name.

```bash
reveal hd download --out ~/trailcam-photos
```

```
~/trailcam-photos/HD/North Ridge/2026-11-25_075146_W1000521.JPG   <- same name as the original
~/trailcam-photos/HD/manifest.csv                                 <- full photo ID, width, height
```

| Option | What it does |
|---|---|
| `--out FOLDER` | Base folder; HD files go in `FOLDER/HD/<camera>/`. Default: `reveal-photos`. |
| `--from` / `--to` / `--camera` / `--photo-id` / `--limit` | Narrow which HD photos to fetch. |
| `--again` | Download again even if already downloaded. |
| `--exif` | Write time, camera name and map pin into each HD photo's EXIF. |
| `--dry-run` | List what would be downloaded. |

It remembers what it has fetched, so repeated runs only get newly arrived HD photos. Each file's size is checked: one that comes back at standard size (1280 px or less) isn't saved as HD and is retried next run.

---

## 7. Videos

Video clips work like HD photos: **request** a clip for a photo, then **download** it after the camera's next check-in.

### `video list`

```bash
reveal video list --from 2026-11-20 --camera "North Ridge"
```

Lists videos with the time, camera, file name and video ID. Clips that haven't finished uploading show as "(not ready)".

### `video download`

```bash
reveal video download --out ~/trailcam-photos

~/trailcam-photos/Videos/North Ridge/2026-11-25_080000_V0001.MP4
~/trailcam-photos/Videos/manifest.csv
```

| Option | What it does |
|---|---|
| `--from` / `--to` / `--camera` / `--limit` | Which videos. |
| `--out FOLDER` | Base folder; videos go in `FOLDER/Videos/<camera>/`. Default: `reveal-photos`. |
| `--again` | Download again even if already downloaded. |
| `--dry-run` | List what would be downloaded. |

It remembers what it has fetched, so repeated runs only get new videos.

### `video request`

Asks cameras to upload a video clip for chosen photos. This may count against your plan.

```bash
reveal video request --camera "North Ridge" --photo-id W1000262
reveal video request --ids-file video_requests.csv --yes
```

Photos are chosen exactly as for `hd request` (`--photo-id`, `--ids-file`, `--from`/`--to`, `--camera`, `--tag`, `--limit`).

---

## 8. Tags and galleries

**Tags** are labels on individual photos, such as Buck, Doe or Turkey. **Galleries** are named albums. They're separate in Reveal: tagging a photo doesn't put it in a gallery. `gallery add --tag` bridges the two.

### `tags`

Lists the tags in your account. Use the names with `--tag` on `download`, `export`, `hd`, `video request` and `gallery add`, or `--untagged` for photos with no tag.

```bash
reveal tags
```

### `tag set` / `tag clear`

Sets a photo's tag (replacing any existing one, as the app does) or removes it.

```bash
reveal tag set Buck --camera "North Ridge" --photo-id W1000262
reveal tag set Doe --ids-file does.csv --yes
reveal tag clear --camera "North Ridge" --photo-id W1000262
```

Photos are chosen as for `hd request`. It lists what will change and asks first.

### `gallery list` / `create` / `rename` / `delete`

```bash
reveal gallery list
reveal gallery create "Bucks 2026"
reveal gallery rename "Bucks 2026" "Bucks 2026 season"
reveal gallery delete "Bucks 2026 season"       # the photos themselves are kept
```

Galleries can be named in full or by a unique part of the name.

### `gallery add` / `gallery remove`

```bash
reveal gallery add "Bucks 2026" --tag Buck                     # every photo tagged Buck
reveal gallery add "Bucks 2026" --tag Buck --from 2026-11-01 --yes
reveal gallery add "Best Of" --camera "North Ridge" --photo-id W1000262
reveal gallery remove "Bucks 2026" --camera "Creek Crossing" --tag Buck
```

Photos are chosen with `--photo-id`, `--ids-file`, `--from`/`--to`, `--camera`, `--tag`/`--untagged` or `--limit`. Photos already in (or not in) the gallery are skipped, so re-running `gallery add --tag Buck` every day keeps a gallery in step with a tag.

### `gallery download`

```bash
reveal gallery download "Bucks 2026" --out ~/trailcam-photos --exif

~/trailcam-photos/Galleries/Bucks 2026/North Ridge/2026-11-20_070000_W1000025.JPG
```

Files already saved are skipped; `--dry-run` lists what would be downloaded.

---

## 9. Camera settings

Settings are changed the way the iPhone app does it: the tool reads the camera's full settings list, changes only what you ask for, and sends the whole list back. Each camera is checked against its own list, so mixed hardware versions are handled.

> **When changes apply:** a camera with *Settings Check = Daily* picks changes up at its next daily check-in. *Hybrid* and *Instant* are quicker but use more battery.

### `settings show`

Lists each setting, its current value and the allowed values.

```bash
reveal --client ios settings show --camera "North Ridge"
reveal --client ios settings show                 # all cameras
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to show (repeatable). Default: all. |
| `--json` | Print the raw settings list. |

### `settings set`

Changes one or more settings on one or more cameras. Write each change as `"Option=Value"` using the names `settings show` lists (capital letters don't matter).

```bash
reveal settings set --camera "North Ridge" "Flash Power=Low"
reveal settings set --all "Motion Sensitivity=Level 7" "Night Mode=Balance"
reveal settings set --camera ridge "GPS Switch=ON" "GPS Number=Once/24 hours"
reveal settings set --file profile.txt --all
```

| Option | What it does |
|---|---|
| `"Option=Value"` | One or more changes. |
| `--file PATH` | Read changes from a file, one `Option=Value` per line (see `settings export`). |
| `--camera ID or NAME` | Cameras to change (repeatable). |
| `--all` | Every camera. `--camera` or `--all` is required. |
| `--force` | Allow changes that can stop a camera capturing or sending photos: FTP, Motion Sensitivity or SD Loop set to OFF. |
| `-y`, `--yes` | Skip the confirmation question. |

It lists every planned change for every camera and asks once. Cameras that already have a value are skipped. If a value isn't valid on any camera, nothing is sent and the valid choices are shown. Time-based settings take `OFF` or a value in the same format as the current one, e.g. `"Delay=00:01:00"`, `"Work Timer=05:30-18:00"`, `"Send Time1=18:30"`.

### `settings compare`

Shows only the settings that differ between cameras, grouped by value, so an odd one out stands out.

```bash
reveal --client ios settings compare
reveal --client ios settings compare --camera "North Ridge" --camera "Creek Crossing"
reveal --client ios settings compare --all --csv settings-grid.csv
```

```
Night Mode
  Balance            North Ridge, Pine Edge, Creek Crossing
  Max.Range          Hilltop

Settings Check
  Daily              North Ridge, Pine Edge, Hilltop
  Hybrid             Creek Crossing
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to compare (repeatable). Default: all. |
| `--all` | Also list the settings that are the same everywhere. |
| `--csv FILE` | Also write every setting for every camera to a spreadsheet (one column per camera). |

### `settings export`

Saves one camera's settings as an editable file, with the allowed values after each line, to use as a template for other cameras.

```bash
reveal --client ios settings export --camera "North Ridge" --out profile.txt
# edit profile.txt: change values, delete lines you don't want to change
reveal settings set --file profile.txt --all
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Required: the camera to copy from. |
| `--out PATH` | File to write. Default: print to the screen. |

Settings that aren't set on the source camera (for example Send Time1 and Send Time2 when Send Type is Timely) are written as commented-out lines, so they're left alone on the other cameras. Lines with an empty or `null` value are skipped.

> **Careful:** every line left in a settings file is applied, including Time Zone and Battery Type. Delete the lines you don't mean to change.

---

## 10. Map pins

Each camera can have a map pin (its location on the app's map). Cameras without built-in GPS only have the pin you set. Pins are stored to 5 decimal places, about 1 metre.

### `location show`

Lists each camera's pin, when it was set, and whether the camera's own GPS is on.

```bash
reveal location show --links
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to show (repeatable). Default: all. |
| `--links` | Add a Google Maps link for each pin. |

### `location set`

Sets one camera's pin, or several from a file.

```bash
reveal location set --camera "North Ridge" --at "45.12345, -90.12345"
reveal location set --camera "Creek Crossing" --lat 45.12400 --lon -90.12000
reveal location set --file pins.csv
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | The camera to set (one). |
| `--at "LAT, LON"` | Coordinates as copied from a map app, latitude first. |
| `--lat` / `--lon` | The same, as two values. |
| `--file CSV` | Several cameras; same format as `location export`. |
| `--force` | Allow a pin more than 25 miles from its old spot or your other cameras. |
| `-y`, `--yes` | Skip the confirmation question. |

It shows each camera's old and new pin and the distance moved, then asks. A pin more than 25 miles from the old one, or from your other cameras when there is no old one, is refused without `--force`. That catches swapped coordinates and a missing minus sign. Unchanged pins are skipped. If a camera's own GPS is on, its reports may replace a manual pin.

### `location export`

Saves every camera's pin to a CSV you can edit in a spreadsheet and load back with `location import`. Cameras without a pin are included with blank coordinates.

```bash
reveal location export --out camera-pins.csv
```

```csv
camera,camera_id,latitude,longitude,pin_set,map_link,camera_gps
North Ridge,860000000000001,45.12345,-90.12345,2026-11-25 22:10,"https://maps.google.com/?q=45.12345,-90.12345",OFF
Creek Crossing,860000000000002,,,,,OFF
```

| Option | What it does |
|---|---|
| `--out CSV` | File to write. Default: `camera-pins.csv`. |
| `--camera ID or NAME` | Cameras to include (repeatable). Default: all. |

### `location import`

Sets pins from an edited export. Only `latitude` and `longitude` are read; cameras are matched by `camera_id`, so renaming a camera doesn't break an old file. Rows with blank coordinates and rows that didn't change are skipped, so re-importing a file is safe.

```bash
reveal location import camera-pins.csv
```

| Option | What it does |
|---|---|
| `CSV` | The edited file. |
| `--force` | As for `location set`. |
| `-y`, `--yes` | Skip the confirmation question. |

Removing a pin isn't supported: Reveal's API keeps a camera's pin once it's set. You can move it with `location set`.

---|---|
| `--camera ID or NAME` | Camera to clear (repeatable). |
| `--all` | Every camera with a pin. `--camera` or `--all` is required. |
| `-y`, `--yes` | Skip the confirmation question. |

---

## 11. Deleting photos

### `delete`

Deletes photos from the Reveal cloud. Without `--yes-delete` it only previews. Originals stay on each camera's SD card until overwritten.

```bash
# 1. Preview and save the full list as a spreadsheet
reveal delete --older-than 30 --only-downloaded ~/trailcam-photos --report preview.csv

# 2. Test on one photo
reveal delete --older-than 30 --only-downloaded ~/trailcam-photos --limit 1 --yes-delete

# 3. Delete the full set (you type the count it shows)
reveal delete --older-than 30 --only-downloaded ~/trailcam-photos --yes-delete
```

| Option | What it does |
|---|---|
| `--from` / `--to` | Photos taken in this date range. |
| `--older-than DAYS` | Photos taken more than DAYS days ago. |
| `--camera ID or NAME` | Only these cameras (repeatable). Default: all. |
| `--only-downloaded FOLDER` | Skip any photo not saved under FOLDER by this tool (checked against the `manifest.csv` files, and that the file exists). |
| `--report [CSV]` | Write the full list to a CSV. Without a name: `reveal-delete-preview_<time>.csv` in the current folder. |
| `--limit N` | At most N photos. Use 1 for a first test. |
| `--yes-delete` | Actually delete. You then type the exact number of photos to confirm. |
| `--confirm-count N` | For unattended runs: delete only if exactly N photos match, instead of typing the number. |
| `--one-at-a-time` | Send one delete request per photo instead of batches (slower; normally not needed). |

Photos are deleted in batches of 25 per request, which is much faster for large clean-ups. If Reveal ever refuses a batch, the rest are deleted one at a time automatically.

#### Safety rules

- It won't run without a date range or `--older-than`, so there is no "delete everything".
- Photos from cameras shared with you are always skipped.
- Every deleted photo is recorded in `reveal-deleted.log` (in the `--only-downloaded` folder, or the current folder).
- `--only-downloaded` only recognises photos saved by this tool; anything else counts as not backed up.

#### Preview report columns

`camera`, `taken_local`, `uploaded_local`, `photo_id`, `filename`, `hd_in_cloud`, `backed_up` (yes / no / unknown without `--only-downloaded`), `local_file`. Skipped photos are counted on screen but not listed.

---

## 12. Troubleshooting tools

### `inspect`

Shows a few real photo records next to the date and link the tool reads from them. Links are shortened so nothing sensitive is printed.

```bash
reveal --client ios inspect --camera 860000000000001
```

| Option | What it does |
|---|---|
| `--size N` | How many photos. Default: 3. |
| `--camera ID` | Only this camera. |

### `raw`

Calls any API path and prints the JSON reply. Anything other than GET asks first.

```bash
reveal --client ios raw photos/v2 size=2
reveal --client ios raw cameras/860000000000001
reveal --client ios raw -X PUT some/path -d '{"key": "value"}'
```

| Option | What it does |
|---|---|
| `path` | API path after `/v1/`. |
| `key=value` | Query parameters (any number). |
| `-X`, `--method` | GET (default), POST, PUT, PATCH or DELETE. |
| `-d`, `--data JSON` | Request body. |
| `-y`, `--yes` | Skip the confirmation question. |

> `raw` prints the full reply, which can include signed photo links and account details. Don't paste it anywhere public.

---

## 13. Your defaults: the config file

Put options you always use in `~/.config/reveal-cli/config.toml` (or set `REVEAL_CONFIG` to another path). Options on the command line always win, and `--no-config` ignores the file for one run.

```bash
reveal config init      # write a commented template
reveal config show      # where it is and what's set
```

```toml
client = "ios"                      # identify as the iPhone app by default
photos_dir = "~/trailcam-photos"    # default --out for download, hd/video/gallery download
workers = 4                         # parallel downloads
with_weather = true                 # weather columns in download manifests
exif = true                         # write EXIF into downloaded photos
```

With that file, `reveal download --new` is the whole daily command.

---

## 14. Running on a schedule

The tool has no scheduler of its own, but its commands are built to run unattended: `download --new` only fetches what's new, and the commands that change things have flags to skip questions (`--yes`, `--confirm-count`). Use your system's scheduler (cron on Linux, launchd on macOS, Task Scheduler on Windows) and call the environment's Python with full paths.

Example: daily at 6 AM with cron (`crontab -e`):

```cron
0 6 * * *  /path/to/reveal_cli/reveal-env/bin/python /path/to/reveal_cli/reveal.py --client ios download --new --out /path/to/trailcam-photos >> /path/to/reveal.log 2>&1
15 6 * * * /path/to/reveal_cli/reveal-env/bin/python /path/to/reveal_cli/reveal.py --client ios hd download --out /path/to/trailcam-photos >> /path/to/reveal.log 2>&1
```

With pipx and a config file (section 13) this shrinks to `/path/to/reveal download --new` (find the path with `which reveal`). `reveal status --fail-on-warn` makes a handy daily check: it exits with code 4 when a battery is low, an SD card is nearly full or a camera has gone quiet.

- Do the first `download --new --from ...` by hand, so a scheduled run can't pull your whole history by accident.
- cron skips runs while the computer is asleep. On macOS, launchd's `StartCalendarInterval` runs a missed job when the Mac wakes.
- If you save into a cloud-synced folder, the sync app uploads the files; the tool doesn't need to know.
- macOS may block scheduled jobs from Desktop, Documents and cloud folders until the program running them is given Full Disk Access (System Settings → Privacy & Security).

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Success (including "nothing new"). |
| `1` | Error, e.g. not logged in, session expired, bad arguments. |
| `2` | Some downloads or deletes failed; they can be retried. |
| `3` | A request (`hd`, `video`, `tag`, `gallery`) did what it could, but some photos couldn't be matched. |
| `4` | `status --fail-on-warn` found something that needs attention. |

---

## 15. Files the tool creates

| File | What it is |
|---|---|
| `~/.config/reveal-cli/tokens.json` | Saved sign-in session (no password). Readable only by your user, but plain text: anyone who copies it can use your account until it expires. Change the location with `REVEAL_TOKEN_FILE`; delete with `logout`. **Never commit it.** |
| `<pull folder>/manifest.csv` | Files in that pull: camera, time taken, full photo ID. |
| `<out>/.reveal-state.json` | Hidden. Where `download --new` left off. |
| `<out>/.reveal.lock` | Hidden. Prevents two `--new` runs into one folder at once. |
| `<out>/.reveal-hd-state.json` | Hidden. HD photos already downloaded. |
| `<out>/HD/manifest.csv` | HD files: camera, time taken, full photo ID, width, height. |
| `<out>/.reveal-video-state.json` | Hidden. Videos already downloaded. |
| `<out>/Videos/manifest.csv`, `<out>/Galleries/<name>/manifest.csv` | Files saved by `video download` and `gallery download`. |
| `~/.config/reveal-cli/config.toml` | Your defaults (section 13). |
| `reveal-export_<time>.csv` | An `export` file, when `--out` isn't given. |
| `reveal-deleted.log` | Every photo the `delete` command removed. |
| `reveal-delete-preview_<time>.csv` | A delete preview report. |
| `camera-pins.csv` | Default name for `location export`. |

---

## 16. Troubleshooting

| Problem | Fix |
|---|---|
| `No module named 'requests'` | Activate the environment or call `reveal-env/bin/python` (section 1). |
| Not logged in / Session expired | Run `reveal login`. |
| `download` finds 0 photos in range | Check the dates, then run `inspect` and look at the "reads time as" lines. If they look wrong, the API's photo format has changed. |
| Unknown camera / matches several cameras | Run `cameras` and use the exact ID or a more specific name. |
| `Can't apply: choose one of …` | That value isn't offered on that camera; use one of the listed values. |
| A setting change doesn't show on the camera | It applies at the camera's next check-in (daily by default). |
| `hd download`: came back at standard size | The HD original hasn't arrived yet; it's retried next run. |
| Camera file numbers repeat across cameras | Add exactly one `--camera`, or use the full photo ID. |
| Pin refused: more than 25 miles | Check latitude comes first and longitude has its minus sign; use `--force` if it's really right. |
| Another download into this folder is already running | Wait for the other run, or delete a stale `.reveal.lock` if nothing is running. |
| `EXIF writing needs the 'piexif' package` | Install it: `pip install piexif` (pipx installs it for you). |
| `Tag '…' not found` / `Gallery '…' not found` | Run `reveal tags` or `reveal gallery list` for the exact names. |
| A video shows "(not ready)" | The clip hasn't finished uploading; `video download` picks it up on a later run. |
| `Can't read the date '…'` | Use `YYYY-MM-DD`, `today`, `yesterday`, `7d` or `2w`. |
| A config setting seems ignored | Run `reveal config show`; command-line options win over the file, and `--no-config` skips it. |
| API error 401 or 403 | Sign in again. If it persists with `--client ios`, the app's identifier may have changed; try `--client web` or `--ua`. |

---

## Contributing

Pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). The test suite uses a fake Reveal API, so it runs without an account: `pip install ".[test]"` then `pytest`. GitHub runs it on every pull request. Every change to `main` goes through a pull request and needs the maintainer's approval.

## License

[PolyForm Noncommercial License 1.0.0](LICENSE.md). You may use, copy, modify and share this software for **noncommercial purposes only**, such as personal use, hobby projects, research, or use by charities, schools and other noncommercial organizations. **Commercial use is not permitted** without separate written permission from the copyright holder.

Because it restricts commercial use, this is a *source-available* license rather than an OSI-approved open-source license.

Required Notice: Copyright 2026 jrprice78 (https://github.com/jrprice78/reveal_cli)
