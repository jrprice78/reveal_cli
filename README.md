# reveal_cli

An unofficial, source-available command-line tool for **Tactacam Reveal** cellular trail cameras. Bulk-download photos by date range or incrementally, request and download HD originals, change camera settings across many cameras at once, set map pins, and clean up old photos, all from one Python script.

> [!WARNING]
> **Disclaimer: unofficial, unaffiliated, use at your own risk.**
>
> - This project is **not made, endorsed, sponsored or supported by Tactacam**. "Tactacam" and "Reveal" are trademarks of their respective owner and are used here only to describe what the tool works with.
> - It talks to the **private, undocumented API** that the Reveal iPhone app and the account.revealcellcam.com portal use. That API can change at any time without notice, which may break this tool or make it behave unexpectedly.
> - **You are responsible for how you use it.** Use it only with your own account and cameras, and review Tactacam's terms of service before using it. Automated access may be restricted by those terms.
> - Some commands **change your cameras or delete photos from the cloud**. They preview first and ask before sending anything, but deletions can't be undone, and a wrong setting can stop a camera from capturing or sending photos until you fix it.
> - The software is provided **"as is", without warranty of any kind**, under the [PolyForm Noncommercial License 1.0.0](LICENSE.md). The authors are not liable for any lost photos, changed settings, data charges, plan charges, account actions or other damage arising from its use.

---

## Contents

1. [Requirements and setup](#1-requirements-and-setup)
2. [How commands are written](#2-how-commands-are-written)
3. [Signing in](#3-signing-in)
4. [Cameras](#4-cameras)
5. [Downloading photos](#5-downloading-photos)
6. [HD photos](#6-hd-photos)
7. [Camera settings](#7-camera-settings)
8. [Map pins](#8-map-pins)
9. [Deleting photos](#9-deleting-photos)
10. [Troubleshooting tools](#10-troubleshooting-tools)
11. [Running on a schedule](#11-running-on-a-schedule)
12. [Files the tool creates](#12-files-the-tool-creates)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Requirements and setup

- Python 3.9 or newer (macOS, Linux or Windows)
- Two packages: `requests` and `pycognito` (see `requirements.txt`)
- A Tactacam Reveal account with at least one camera

### Install

Keep the tool in its own folder with a private Python environment:

```bash
git clone https://github.com/jrprice78/reveal_cli.git
cd reveal_cli
python3 -m venv reveal-env
reveal-env/bin/pip install -r requirements.txt     # Windows: reveal-env\Scripts\pip install -r requirements.txt
```

### Every time you open a terminal

```bash
cd reveal_cli
source reveal-env/bin/activate                     # Windows: reveal-env\Scripts\activate
python reveal.py --help
```

Or call the environment's Python directly without activating (this is also what scheduled jobs should do):

```bash
/path/to/reveal_cli/reveal-env/bin/python /path/to/reveal_cli/reveal.py cameras
```

> `ModuleNotFoundError: No module named 'requests'` means the command ran under a Python without the packages (often plain `python3`). Activate the environment or use its Python as shown above.

---

## 2. How commands are written

Options for the whole tool go **before** the command name; options for the command go after it.

```
python reveal.py [--client ios] <command> [options]
```

### Global options

| Option | What it does |
|---|---|
| `--client ios` | Identify as the Reveal iPhone app. Recommended for everything. `settings set`, `hd`, `location` and `delete` always use it. |
| `--client web` | Identify as the web portal (the default). |
| `--ua STRING` | Override the iPhone app identifier. Only needed if the server starts rejecting the built-in one (captured from Reveal 5.12.1). Also settable with the `REVEAL_MOBILE_UA` environment variable. |
| `-h`, `--help` | Help for any command, e.g. `python reveal.py hd request --help`. |

### Picking cameras

Camera IDs and names come from the `cameras` command. Most commands take `--camera`, which you can repeat.

- **settings, hd, location** and **delete** accept an ID, a full name, or a unique part of a name (`--camera "North Ridge"` or `--camera ridge`). If a name matches more than one camera, the command stops and lists them instead of guessing.
- **download, motion, inspect, rename** and **snap** need the camera ID.

### Dates and photo IDs

Dates are `YYYY-MM-DD`, whole days in your computer's local time. `--from` and `--to` include the day you give, and refer to when a photo was **taken**.

Each camera numbers its own photos (W1000308, W1000309, ...), so the same number appears on many cameras. The **full photo ID**, such as `860000000000001-100-2-11252026105648-W1000308.JPG`, is unique and is what `manifest.csv` records.

---

## 3. Signing in

### `login`

Signs in and saves the session so later commands don't ask again. You're prompted for your password; it is never stored.

```bash
python reveal.py login --email you@example.com
```

| Option | What it does |
|---|---|
| `--email EMAIL` | Your Reveal account email. If left out, you're asked for it. |

The session renews itself. Eventually the server requires a fresh sign-in; commands then stop with *Session expired* and you run `login` again. Each computer needs its own login.

### `logout`

Deletes the saved session from this computer.

```bash
python reveal.py logout
```

---

## 4. Cameras

### `cameras`

Lists your cameras with their IDs and names.

```bash
python reveal.py --client ios cameras
```

| Option | What it does |
|---|---|
| `--json` | Print everything the server returns for each camera (status, battery, signal, firmware, settings and more). |

### `rename`

Renames a camera, after showing the old and new name.

```bash
python reveal.py --client ios rename 860000000000001 "Creek Crossing"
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
python reveal.py --client ios snap 860000000000001
```

| Option | What it does |
|---|---|
| `camera_id` | The camera's ID. |
| `-y`, `--yes` | Skip the confirmation question. |

### `motion`

Turns motion detection on or off. Without `--camera` it applies to every camera.

```bash
python reveal.py --client ios motion off --camera 860000000000001
python reveal.py --client ios motion on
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

#### Examples

```bash
# Every photo from every camera
python reveal.py --client ios download

# Preview, then a 10-photo test
python reveal.py --client ios download --from 2026-11-01 --dry-run
python reveal.py --client ios download --from 2026-11-01 --limit 10

# A date range from two cameras into a chosen folder
python reveal.py --client ios download --from 2026-11-01 --to 2026-11-24 \
    --camera 860000000000001 --camera 860000000000002 --out ~/trailcam-photos

# Finish an interrupted pull
python reveal.py --client ios download --resume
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
python reveal.py --client ios download --new --from 2026-11-23 --out ~/trailcam-photos
```

---

## 6. HD photos

Cameras send a smaller version of each photo over cellular (about 1024×768). The full-resolution original stays on the camera's SD card until it is requested. Getting HD is two steps: **request** it, then **download** it after the camera's next check-in. How many HD requests you can make depends on your Reveal plan.

### `hd request`

Asks cameras to upload HD originals. Photos that already have HD are skipped. Requests are sent in batches of up to 25, the same request the app makes.

```bash
python reveal.py hd request --camera "North Ridge" --photo-id W1000262
python reveal.py hd request --photo-id 860000000000001-100-2-11252026105648-W1000308.JPG
python reveal.py hd request --camera "Creek Crossing" --from 2026-11-25
python reveal.py hd request --ids-file hd_requests.csv --yes
```

| Option | What it does |
|---|---|
| `--photo-id ID` | A full photo ID, or a camera file number (`W1000262`) together with exactly one `--camera`. File numbers repeat across cameras, so a bare number without a camera is refused. Repeatable. |
| `--ids-file CSV` | A list to request: columns `camera,photo_id`, one photo per line. `camera` can be a name or ID, and may be blank when `photo_id` is a full ID. |
| `--from` / `--to` | Photos taken in this date range. |
| `--camera ID or NAME` | Only these cameras (repeatable). |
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
python reveal.py hd download --out ~/trailcam-photos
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
| `--dry-run` | List what would be downloaded. |

It remembers what it has fetched, so repeated runs only get newly arrived HD photos. Each file's size is checked: one that comes back at standard size (1280 px or less) isn't saved as HD and is retried next run.

---

## 7. Camera settings

Settings are changed the way the iPhone app does it: the tool reads the camera's full settings list, changes only what you ask for, and sends the whole list back. Each camera is checked against its own list, so mixed hardware versions are handled.

> **When changes apply:** a camera with *Settings Check = Daily* picks changes up at its next daily check-in. *Hybrid* and *Instant* are quicker but use more battery.

### `settings show`

Lists each setting, its current value and the allowed values.

```bash
python reveal.py --client ios settings show --camera "North Ridge"
python reveal.py --client ios settings show                 # all cameras
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to show (repeatable). Default: all. |
| `--json` | Print the raw settings list. |

### `settings set`

Changes one or more settings on one or more cameras. Write each change as `"Option=Value"` using the names `settings show` lists (capital letters don't matter).

```bash
python reveal.py settings set --camera "North Ridge" "Flash Power=Low"
python reveal.py settings set --all "Motion Sensitivity=Level 7" "Night Mode=Balance"
python reveal.py settings set --camera ridge "GPS Switch=ON" "GPS Number=Once/24 hours"
python reveal.py settings set --file profile.txt --all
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

### `settings export`

Saves one camera's settings as an editable file, with the allowed values after each line, to use as a template for other cameras.

```bash
python reveal.py --client ios settings export --camera "North Ridge" --out profile.txt
# edit profile.txt: change values, delete lines you don't want to change
python reveal.py settings set --file profile.txt --all
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Required: the camera to copy from. |
| `--out PATH` | File to write. Default: print to the screen. |

> **Careful:** every line left in a settings file is applied, including Time Zone and Battery Type. Delete the lines you don't mean to change.

---

## 8. Map pins

Each camera can have a map pin (its location on the app's map). Cameras without built-in GPS only have the pin you set. Pins are stored to 5 decimal places, about 1 metre.

### `location show`

Lists each camera's pin, when it was set, and whether the camera's own GPS is on.

```bash
python reveal.py location show --links
```

| Option | What it does |
|---|---|
| `--camera ID or NAME` | Cameras to show (repeatable). Default: all. |
| `--links` | Add a Google Maps link for each pin. |

### `location set`

Sets one camera's pin, or several from a file.

```bash
python reveal.py location set --camera "North Ridge" --at "45.12345, -90.12345"
python reveal.py location set --camera "Creek Crossing" --lat 45.12400 --lon -90.12000
python reveal.py location set --file pins.csv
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
python reveal.py location export --out camera-pins.csv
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
python reveal.py location import camera-pins.csv
```

| Option | What it does |
|---|---|
| `CSV` | The edited file. |
| `--force` | As for `location set`. |
| `-y`, `--yes` | Skip the confirmation question. |

Removing a pin isn't supported yet.

---

## 9. Deleting photos

### `delete`

Deletes photos from the Reveal cloud. Without `--yes-delete` it only previews. Originals stay on each camera's SD card until overwritten.

```bash
# 1. Preview and save the full list as a spreadsheet
python reveal.py delete --older-than 30 --only-downloaded ~/trailcam-photos --report preview.csv

# 2. Test on one photo
python reveal.py delete --older-than 30 --only-downloaded ~/trailcam-photos --limit 1 --yes-delete

# 3. Delete the full set (you type the count it shows)
python reveal.py delete --older-than 30 --only-downloaded ~/trailcam-photos --yes-delete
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

#### Safety rules

- It won't run without a date range or `--older-than`, so there is no "delete everything".
- Photos from cameras shared with you are always skipped.
- Every deleted photo is recorded in `reveal-deleted.log` (in the `--only-downloaded` folder, or the current folder).
- `--only-downloaded` only recognises photos saved by this tool; anything else counts as not backed up.

#### Preview report columns

`camera`, `taken_local`, `uploaded_local`, `photo_id`, `filename`, `hd_in_cloud`, `backed_up` (yes / no / unknown without `--only-downloaded`), `local_file`. Skipped photos are counted on screen but not listed.

---

## 10. Troubleshooting tools

### `inspect`

Shows a few real photo records next to the date and link the tool reads from them. Links are shortened so nothing sensitive is printed.

```bash
python reveal.py --client ios inspect --camera 860000000000001
```

| Option | What it does |
|---|---|
| `--size N` | How many photos. Default: 3. |
| `--camera ID` | Only this camera. |

### `raw`

Calls any API path and prints the JSON reply. Anything other than GET asks first.

```bash
python reveal.py --client ios raw photos/v2 size=2
python reveal.py --client ios raw cameras/860000000000001
python reveal.py --client ios raw -X PUT some/path -d '{"key": "value"}'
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

## 11. Running on a schedule

The tool has no scheduler of its own, but its commands are built to run unattended: `download --new` only fetches what's new, and the commands that change things have flags to skip questions (`--yes`, `--confirm-count`). Use your system's scheduler (cron on Linux, launchd on macOS, Task Scheduler on Windows) and call the environment's Python with full paths.

Example: daily at 6 AM with cron (`crontab -e`):

```cron
0 6 * * *  /path/to/reveal_cli/reveal-env/bin/python /path/to/reveal_cli/reveal.py --client ios download --new --out /path/to/trailcam-photos >> /path/to/reveal.log 2>&1
15 6 * * * /path/to/reveal_cli/reveal-env/bin/python /path/to/reveal_cli/reveal.py --client ios hd download --out /path/to/trailcam-photos >> /path/to/reveal.log 2>&1
```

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
| `3` | `hd request` sent what it could, but some lines couldn't be matched. |

---

## 12. Files the tool creates

| File | What it is |
|---|---|
| `~/.config/reveal-cli/tokens.json` | Saved sign-in session (no password). Readable only by your user, but plain text: anyone who copies it can use your account until it expires. Change the location with `REVEAL_TOKEN_FILE`; delete with `logout`. **Never commit it.** |
| `<pull folder>/manifest.csv` | Files in that pull: camera, time taken, full photo ID. |
| `<out>/.reveal-state.json` | Hidden. Where `download --new` left off. |
| `<out>/.reveal.lock` | Hidden. Prevents two `--new` runs into one folder at once. |
| `<out>/.reveal-hd-state.json` | Hidden. HD photos already downloaded. |
| `<out>/HD/manifest.csv` | HD files: camera, time taken, full photo ID, width, height. |
| `reveal-deleted.log` | Every photo the `delete` command removed. |
| `reveal-delete-preview_<time>.csv` | A delete preview report. |
| `camera-pins.csv` | Default name for `location export`. |

---

## 13. Troubleshooting

| Problem | Fix |
|---|---|
| `No module named 'requests'` | Activate the environment or call `reveal-env/bin/python` (section 1). |
| Not logged in / Session expired | Run `python reveal.py login`. |
| `download` finds 0 photos in range | Check the dates, then run `inspect` and look at the "reads time as" lines. If they look wrong, the API's photo format has changed. |
| Unknown camera / matches several cameras | Run `cameras` and use the exact ID or a more specific name. |
| `Can't apply: choose one of …` | That value isn't offered on that camera; use one of the listed values. |
| A setting change doesn't show on the camera | It applies at the camera's next check-in (daily by default). |
| `hd download`: came back at standard size | The HD original hasn't arrived yet; it's retried next run. |
| Camera file numbers repeat across cameras | Add exactly one `--camera`, or use the full photo ID. |
| Pin refused: more than 25 miles | Check latitude comes first and longitude has its minus sign; use `--force` if it's really right. |
| Another download into this folder is already running | Wait for the other run, or delete a stale `.reveal.lock` if nothing is running. |
| API error 401 or 403 | Sign in again. If it persists with `--client ios`, the app's identifier may have changed; try `--client web` or `--ua`. |

---

## Contributing

Pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Every change to `main` goes through a pull request and needs the maintainer's approval.

## License

[PolyForm Noncommercial License 1.0.0](LICENSE.md). You may use, copy, modify and share this software for **noncommercial purposes only**, such as personal use, hobby projects, research, or use by charities, schools and other noncommercial organizations. **Commercial use is not permitted** without separate written permission from the copyright holder.

Because it restricts commercial use, this is a *source-available* license rather than an OSI-approved open-source license.

Required Notice: Copyright 2026 jrprice78 (https://github.com/jrprice78/reveal_cli)
