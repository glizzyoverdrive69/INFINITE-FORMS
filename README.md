# Infinite Forms

**Tools to work smarter, not harder.**

A native DaVinci Resolve Studio automation panel for tourism video
post-production. Built as a UIManager plugin — one floating panel, thirteen
tools, designed around a real studio pipeline (shoot notes and scripts in,
sorted bins, reels, stems and subtitles out).

## Features

| Tool | What it does |
|---|---|
| **Auto Lower Thirds** | Reads clips across V1–V4 and stamps a templated Text+ lower third for each on V5, labelled from the clip's location bin |
| **Bin Finder** | Instant ranked search across every bin (and optionally every file name) in the Media Pool — jump anywhere in two keystrokes. Fuzzy and multi-word queries (`ep3 aud`, `bkgm` → Buckingham Palace), search as you type, Enter to open, and it switches to the Edit page so the jump is actually visible from Colour or Fairlight. Pinnable, with a compact mode that is just a search bar until you type, then expands to show results |
| **Clip Count** | Counts the clips in every location bin of a destination, with photographer folders rolled up into their location. The report is scrollable and can be copied straight out |
| **Colour Cross Check** | Tick a set of timelines (filter + "tick all shown" makes it two clicks) and it finds every shot -- same source clip, any in/out points -- that is graded differently between them. Each use is compared on its grade exported as a LUT (every colour change, down to a nudged wheel), the tools in its nodes (windows, NR and other spatial work a LUT can't hold; window positions and tracking are ignored, since a reframe moves them and Resolve doesn't copy tracking) and, optionally, its colour group. The scan opens the Color page (Resolve only exports grades from there) but never moves the playhead, shows a progress bar with Cancel, and puts your page back afterwards. Then step through the mismatches shot by shot: each grade variant gets a full-frame preview (from clips actually visible in the edit, at the same source frame for every variant, scaling with the window), where it's used, when its grade last changed, and **Show in Resolve** to judge it in the real viewer. Resolve doesn't timestamp grades, so Cross Check keeps its own history: it spots changes between its runs and knows when it applied a grade, and badges the LATEST CHANGE. Pick the one you like and it is copied to every other use, with each clip's old grade kept as a local version and every copy re-checked afterwards |
| **Colour Grading Prep** | Assigns every clip on a timeline to the right client colour group and verifies timeline format/colour settings |
| **Create Photographer Folders** | Adds a named photographer folder to every location bin of a destination and moves that bin's clips into it, with a preview first |
| **Export Stems** | Pick a timeline and a folder. Each audio track is soloed in turn and rendered as its own MP3 or WAV, named after the track. Track mutes and render settings are put back afterwards |
| **Match Grades** | Copies the grades from a main timeline onto the same shots in one or more other timelines, and labels every clip it graded Lime |
| **Rename Video & Audio Tracks** | Applies the standard track layout (VIDEO A/B, GRAPHICS, CAM AUDIO, MUSIC 1/2, TEMP VO, HUMAN VO, SFX 1/2, MASTER) in one click |
| **Replace Camera Audio** | Restores embedded camera audio for every clip on V1 to a dedicated mono track, frame-accurate |
| **Script to Subtitles** | Give it the script (PDF, .docx or .txt) and it times the captions against the VO track already on the timeline, then saves an .srt named after the timeline. Resolve's transcription does the listening and the script supplies the wording, so place names come out the way the writer wrote them; headings and shot notes are left out. Translation scripts with the English source in a column beside the translation are fine too: only the language being voiced is used. So are scripts with two drafts of the translation side by side: the captions come from the draft that was voiced. Queue up to six videos at once: point it at the city's script folder (subfolders are searched) or add the scripts yourself, and each is paired with its timeline by name (timelines listed most recently changed first), with the language (EN, PT and others) read from the name. Captions are two lines at most and one line when it fits. A "Caption lines" choice switches to single-line captions of up to 58 characters. Each caption holds for a second after its last word unless the next one starts sooner. Two-liners are bottom-heavy, unless the top line can end on a comma |
| **Sort by Shoot Notes** | Parses a shoot-notes .docx (themes → POIs) and reorganises a destination's location bins into Theme/POI folder hierarchies, colour-coding every clip per theme — with a preview mode and a missed-POI checklist |
| **Sort Old Footage** | Asks which photographer and shoot to keep, then moves every other photographer folder in RAW-MEDIA into ZZZ_OLD FOOTAGE inside matching location folders, and deletes the empty folders left behind. "Keep Modern Shoots" also keeps everything from 2024 onwards |
| **Writer's Reel Layout** | Builds the writer's reel from a destination's sorted bins: full-length clips grouped by theme and POI in shoot-notes order, a gap between groups, and the timeline named after the city |

The location matching throughout is fuzzy and battle-tested: misspellings
("Greenwhich", "Buckingam palace"), spacing drift ("China town" /
"Chinatown"), accented names, abbreviations, and sub-locations rolling up
to their parent POI.

## Requirements

- **DaVinci Resolve Studio** (the free edition lacks the UI toolkit)
- **macOS** with [python.org](https://python.org) Python 3 installed
- **python-docx** in Resolve's Python — a one-click installer script is
  included (`scripts/install_python_docx.py`)

## Installation

**Double-click `One Click Install Infinite Forms.command`.** It checks
every dependency (and tells you which ones are fatal versus which just
cost you a feature), validates the plugin file, copies it and the docx
helper into Resolve's Scripts folder, backs up any previous install, and
installs `python-docx` into whichever Python Resolve is using. Then
restart Resolve and launch **infinite_forms_plugin** from
Workspace > Scripts > Utility.

If macOS blocks the installer as coming from an unidentified developer,
right-click it > **Open** — Gatekeeper flags any downloaded script, and
you only clear it once.

See **[INSTALL.md](INSTALL.md)** for the full fresh-machine guide: the
prerequisites the installer can't handle for you (Resolve Studio, Python,
and the one scripting preference), the manual equivalent of every step,
the per-project assets each feature expects, and a troubleshooting table.

## Repository layout

```
infinite_forms_plugin.py      The plugin -- single file, no dependencies
                              beyond python-docx
One Click Install Infinite Forms.command
                              Double-click installer (macOS): dependency
                              checks, validate, install, python-docx.
                              Must keep its executable bit to stay
                              double-clickable
INSTALL.md                    Fresh-machine installation guide
CHANGELOG.md                  What changed in each build
scripts/
  install_python_docx.py      Installs python-docx into Resolve's Python,
                              run from inside Resolve
docs/
  ui_mockup.html              Interactive HTML mockup of the panel UI
```

## Releasing an update

To publish a new version:

1. Bump `BUILD_TAG` at the top of `infinite_forms_plugin.py`
2. Set the `VERSION` file to the exact same string
3. Commit and push both together

Both steps matter: the check compares the repo's `VERSION` against the
installed `BUILD_TAG`, so a release that bumps only one of them is
invisible to everyone. Keep the `YYYY-MM-DD.N` format: builds are ordered
by it, so only a *newer* release is offered — a test build that's ahead of
the release is never offered a "downgrade" back to it.

There are three ways an installed copy finds out, and all three can
install the update in place:

- **Automatically at launch** — every time the panel opens it checks once,
  with a 3-second timeout so a slow network can't delay the window. The
  result always lands in the panel log, including "up to date", so you can
  see that it ran. Anything you have to act on — a new build, a private
  repo — also pops a dialog once the panel is up, with **Update now** and
  **Open GitHub page** buttons. Being offline is reported to the Console
  only, so a machine that's offline on purpose isn't nagged every launch.
  Set `UPDATE_STARTUP_DIALOG = False` to keep launch findings in the log
  only.
- **Check for Update** at the bottom of the panel — the same check on
  demand, with the same buttons. This is the way in for a release
  published while the panel was already open.
- **The Update button** in the panel header — appears only when the launch
  check found a new build.

**Update now** downloads the plugin from GitHub and validates it before
touching anything (size, full compile, end-of-file marker, and its
`BUILD_TAG` matching `VERSION`). Both files are read from the exact commit
at the tip of the branch, looked up through GitHub's API: for a few minutes
after a push GitHub's raw-file cache serves old and new copies of a branch
side by side, but a file at a commit never changes, so the version
announced and the file installed always match. If the API is unreachable or
rate-limited (60 calls an hour per network) it falls back to the branch,
and the `BUILD_TAG` check refuses a stale file with "try again shortly". The previous version is kept
as a `.bak` alongside, the swap is atomic, and the installed file is
re-checked — a bad result is rolled back. Then close the panel and reopen it
from Workspace > Scripts > Utility. If anything fails, the dialog offers
**Open GitHub page** to download the project and run the installer by hand.
Downloads fall back to `curl` when the Python Resolve uses has no HTTPS
certificates, so a missing `Install Certificates.command` no longer blocks
updates.

Builds older than `2026-10-09.1` shipped with a dead Update button, so
those machines need one manual update (download the project, run the
installer); from then on the button works.

All of this needs `UPDATE_REPO` (top of the plugin file) pointing at a
**public** repo. While the repo is private, GitHub answers 404 to an
unauthenticated request, and the check reports **"repo set to private"**.

## Notes

- The panel prints staged startup banners to the Console
  (`Workspace > Console`, Py3 tab) — if it ever fails to open, the last
  banner printed identifies the failure stage.
- Bin label colours aren't scriptable in the Resolve API; the Sort
  feature colours all clips and tells you when the theme folders need a
  manual right-click > colour.
