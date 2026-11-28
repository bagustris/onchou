# third-party

Vendored libraries the browser app loads at runtime. Each one sits in its own
folder with its licence files and a `NOTICE.md` that records where it came
from, so it can be re-fetched and checked rather than trusted.

Nothing here is required by the static app. Files in this folder are loaded
lazily, only when a feature that needs them is used, and every caller has a
fallback for when loading fails.

| Folder | What | Used by | Licence |
|---|---|---|---|
| `aubiojs/` | aubio pitch tracking compiled to WebAssembly | `js/live-pitch.js`, for the pitch-accent mode's real-time pitch | MIT (wrapper) + **GPL-3.0-or-later (aubio)** |

## Updating

Replace the files, update the version and SHA-256 in the folder's
`NOTICE.md`, and bump `CACHE_VERSION` in `sw.js`. A changed file under a
stale cache version is served stale to installed PWAs.
