# Orchenizer

A Docker app that tidies new music before it enters your library.

```
Music/                      <- mounted at /music (your library root)
├── _Holding/               <- the holding cell: drop album folders here
│   └── OK Computer/
├── Radiohead/
│   └── Pablo Honey/
└── ...
```

## Workflow

1. **Drop** album folders into `_Holding/`.
2. **Process** (automatic when something new appears, or "Scan now"): reads tags, finds the release on
   MusicBrainz, downloads cover art from the Cover Art Archive *only if the album has none*, and collapses
   MusicBrainz's specific genres onto your own list (`/config/genres.yml`). Nothing in the files changes yet.
3. **Review** at `http://<host>:8080`: edit the artist folder, album folder or genre, then approve or skip.
4. **File**: on approval the genre tag is written (and the cover embedded), and the album moves up into the
   library as `Artist/Album`. The artist name is fuzzy-matched against existing folders
   (`Beyonce` -> `Beyoncé`, `Radiohed` -> `Radiohead`, `Beatles` -> `The Beatles`); with no match above the
   threshold a new artist folder is created. The review screen shows which happened and how close the match was.

**Loose files are fine.** Dump files straight into `_Holding/` (or a folder that mixes several albums) and they
are grouped into albums by their album tag, then filed as `Artist/Album/`. Multi-disc albums are split into
`Disc 1`, `Disc 2`... from the disc-number tag. Because the folder name comes from the tags, review it on the
approval screen; files with no album tag land in "Unknown Album" with a warning so you can name them yourself.

Safety: an existing destination is never overwritten, and short names (4 characters or fewer) only match exactly.

## Install and update (ZimaOS / CasaOS)

Paste `docker-compose.yml` into **App Store -> Custom Install -> Import** (set `MB_CONTACT` to your email first).
It pulls `ghcr.io/11moo11/orchenizer:latest`, which a GitHub Action (`.github/workflows/docker.yml`) rebuilds and
publishes on every push. When a new image is out, Zima shows an update for the app; press the button.
The library is mounted from `/DATA/Media/Music` (holding cell `_Holding` is created automatically) and settings
live in `/DATA/AppData/orchenizer/config`; change those paths if yours differ.

One-time GitHub step: after the first workflow run, open the repo's **Packages -> orchenizer -> Package settings**
and set visibility to **Public**, otherwise the box cannot pull it.

To build from source instead: `docker build -t orchenizer .` and point `image:` at it.

## Settings

| Variable | Default | |
|---|---|---|
| `MB_CONTACT` | `unset` | Email/URL sent to MusicBrainz in the User-Agent (their policy asks for it) |
| `ARTIST_MATCH_THRESHOLD` | `88` | Fuzzy-match cutoff, 0-100. Lower = more merging |
| `SCAN_INTERVAL` | `30` | Seconds between cheap change checks (file names/sizes/times only; tags are read only when something changed). `0` = manual only |
| `SETTLE_SECONDS` | `30` | A scan waits until the newest file has been untouched this long, so half-finished downloads aren't processed |
| `EMBED_COVERS` | `true` | Embed cover art in mp3/flac/m4a on approval (a `cover.jpg` is kept regardless) |
| `HOLDING_NAME` | `_Holding` | Holding folder name inside the library |

Genre rules live in `/config/genres.yml` (seeded on first run). Each of your genres lists keywords;
`black metal` matches `symphonic black metal`. Set `max_genres`, and `unmatched` (`other`/`keep`/`leave`).

## Notes

- Formats: mp3, flac, m4a/mp4, ogg/opus (cover embedding: mp3, flac, m4a). Multi-disc folders (`CD1`, `Disc 2`) stay together.
- There is no login. Keep the port on your LAN, or put it behind a reverse proxy.
- Tests: `pip install -r requirements.txt pytest && pytest`
