# Orchenizer

A Docker app that tidies new music before it enters your library.

```
Music/                      <- mounted at /music (your library root)
├── _Green Room/            <- the Green Room: drop album folders here
│   └── OK Computer/
├── Radiohead/
│   └── Pablo Honey/
└── ...
```

## Workflow

1. **Drop** album folders into the Green Room (`_Green Room/`).
2. **Process** (automatic when something new appears, or "Scan now"): reads tags, finds the release on
   MusicBrainz, downloads cover art from the Cover Art Archive *only if the album has none*, and collapses
   MusicBrainz's specific genres onto your own list (`/config/genres.yml`). Nothing in the files changes yet.
3. **Review** at `http://<host>:8080`: edit the artist folder, album folder or genre, then approve or skip.
4. **File**: on approval the genre tag is written (and the cover embedded), and the album moves up into the
   library as `Artist/Album`. The artist name is fuzzy-matched against existing folders
   (`Beyonce` -> `Beyoncé`, `Radiohed` -> `Radiohead`, `Beatles` -> `The Beatles`); with no match above the
   threshold a new artist folder is created. The review screen shows which happened and how close the match was.

**Loose files are fine.** Dump files straight into the Green Room (or a folder that mixes several albums) and they
are grouped into albums by their album tag, then filed as `Artist/Album/`. Multi-disc albums are split into
`Disc 1`, `Disc 2`... from the disc-number tag. Because the folder name comes from the tags, review it on the
approval screen; files with no album tag land in "Unknown Album" with a warning so you can name them yourself.

Folders in the library whose names start with `_` or `.` are never treated as artists.

Safety: an existing destination is never overwritten, and short names (4 characters or fewer) only match exactly.

## Install and update (ZimaOS / CasaOS)

Paste `docker-compose.yml` into **App Store -> Custom Install -> Import** (set `MB_CONTACT` to your email first).
It pulls `ghcr.io/11moo11/orchenizer:latest`, which a GitHub Action (`.github/workflows/docker.yml`) rebuilds and
publishes on every push. When a new image is out, Zima shows an update for the app; press the button.
The library is mounted from `/DATA/Media/Music` (the Green Room folder `_Green Room` is created automatically) and settings
live in `/DATA/AppData/orchenizer/config`; change those paths if yours differ.

One-time GitHub step: after the first workflow run, open the repo's **Packages -> orchenizer -> Package settings**
and set visibility to **Public**, otherwise the box cannot pull it.

To build from source instead: `docker build -t orchenizer .` and point `image:` at it.

## Settings page

Open **Settings** in the web UI.

- **Genres** - this tab belongs to the *Genre downsampler* script and is shown only while that script is on. Edit your genre list and keywords, how many genres to keep, and what happens when nothing
  matches. The page explains the scoring and has a **tester**: type genres as MusicBrainz might return them
  (`symphonic black metal*5, shoegaze*2`) and see which keyword scored what, without saving.
- **Themes** - *Record Store* (default: walnut crate panelling, cream record sleeves, 70s stripes), *Sleeve* (the
  light version), plus Modern dark/light, Midnight, Solarized and High contrast, and a custom CSS box (override the
  `--bg`, `--accent`, ... variables or anything else). All fonts and textures ship inside the app - nothing is
  loaded from other sites (fonts: Fraunces, DM Sans, Courier Prime, DM Mono, Doto, all OFL; see `orchenizer/static/fonts/README.txt`). Interface sounds are public-domain (CC0) samples by Kenney and OwlishMedia, credited in `orchenizer/static/sounds/README.txt`; they can be muted with the Sound key on the faceplate or in Settings → General.
- **Scripts** - Python files in `/config/scripts`, run in filename order. Hooks: `on_process(album, ctx)`
  (before review - change genres, artist folder, album folder, add warnings) and `on_filed(album, ctx)` (after
  an album is moved). **The genre downsampler is itself a script** (`10_genre_downsample.py`): edit it to change
  the algorithm, switch it off to get the plain best MusicBrainz genre, or restore the shipped copy. A script can add its own tab with `SETTINGS_TAB` (an auto-generated form; values arrive as `ctx.settings`),
  shown only while the script is enabled. Errors in a
  script are shown on the album card and in the script log and never stop the queue.
  After changing rules or scripts, **Re-run scripts on waiting albums** applies them to what is in the Review tab.

Scripts execute with full access to the container and your music folder, and the app has no login. Keep it on
your LAN, and set `SCRIPT_EDITOR=false` to disable creating/editing scripts (toggling them on/off still works).

## Settings

| Variable | Default | |
|---|---|---|
| `MB_CONTACT` | `unset` | Email/URL sent to MusicBrainz in the User-Agent (their policy asks for it) |
| `ARTIST_MATCH_THRESHOLD` | `88` | Fuzzy-match cutoff, 0-100. Lower = more merging |
| `SCAN_INTERVAL` | `30` | Seconds between cheap change checks (file names/sizes/times only; tags are read only when something changed). `0` = manual only |
| `SETTLE_SECONDS` | `30` | A scan waits until the newest file has been untouched this long, so half-finished downloads aren't processed |
| `EMBED_COVERS` | `true` | Embed cover art in mp3/flac/m4a on approval (a `cover.jpg` is kept regardless) |
| `HOLDING_NAME` | `_Green Room` | Folder name of the Green Room inside the library (an existing `_Holding` folder is still used if that is all there is). Can be overridden live in Settings -> General |
| `SCRIPT_EDITOR` | `true` | Allow creating/editing user scripts from the web UI |

Genre rules are edited on the Settings page (stored in `/config/genres.yml`).

## Notes

- Formats: mp3, flac, m4a/mp4, ogg/opus (cover embedding: mp3, flac, m4a). Multi-disc folders (`CD1`, `Disc 2`) stay together.
- There is no login. Keep the port on your LAN, or put it behind a reverse proxy.
- Tests: `pip install -r requirements.txt pytest && pytest`


## YOLO mode

Settings → General → Approval switches from *User approved* (the default: albums wait on the Review screen) to *YOLO*. In YOLO mode an album that has been looked up on MusicBrainz at or above a confidence you choose (default 95%), has no warnings and whose destination doesn't already exist is filed into its artist folder automatically. Everything else stays in review with the reason shown on its card. Filing writes tags and moves files with no undo.

## Incomplete albums and duplicates

- An album is only processed once it looks complete: Orchenizer reads the track numbers first and each disc must hold as many files as its last track number (so a Soulseek download that is still arriving waits under *Waiting for tracks* and is picked up automatically when the missing files land). Files with no track numbers at all can't be judged and are let through.
- If the destination folder already exists the album is an error, unless it holds **more tracks and higher quality** (lossless beats lossy; lossy must beat the old bitrate by 16 kbps). Then it replaces the old copy, which is moved to `_Replaced/` in your library rather than deleted.
- Track numbers come from the tags, or from file names like `01 - Title` when the tags have none.
- If part of an album was already filed (say tracks 1, 3, 5 landed before the rest arrived), the remaining tracks are judged together with the filed ones. When they complete it, they are **added to the existing folder** rather than treated as a clash — as long as no track number appears on both sides.
