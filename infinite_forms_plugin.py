#!/usr/bin/env python3
"""
Infinite Forms Plugin
======================
A floating control panel for DaVinci Resolve Studio, built with Fusion's
UIManager. Runs as its own window alongside Resolve rather than docking
into it -- there's no true panel-docking system for third-party tools,
so this behaves like a tool palette that floats on top.

Install (macOS):
  1. Copy this file into:
     ~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/
     (create the "Utility" folder if it doesn't already exist)
  2. In Resolve: Preferences > General > External scripting using -> Local
  3. Workspace > Scripts > Utility > infinite_forms_plugin
     (Resolve lists scripts by filename, not by the window title below)

Requires DaVinci Resolve Studio -- the UIManager used here isn't available
in the free version.
"""

BUILD_TAG = "2026-12-14.1"
print(f"[Infinite Forms] script starting -- build {BUILD_TAG}")

# --- Auto-update -------------------------------------------------------
# The GitHub "username/repo" the update check reads from. The repo must be
# PUBLIC and contain a VERSION file (whose content matches the plugin's
# BUILD_TAG) plus the plugin file itself, both at the repo root on
# UPDATE_BRANCH. Leave UPDATE_REPO empty to disable all update behaviour,
# including the panel's Check for Update button.
UPDATE_REPO = "glizzyoverdrive69/INFINITE-FORMS"
UPDATE_BRANCH = "main"
UPDATE_PLUGIN_FILENAME = "infinite_forms_plugin.py"

# Every launch checks for an update automatically. When that check finds
# something worth acting on -- a newer build, a private repo, missing
# certificates -- it pops the same dialog the Check for Update button
# shows, so it cannot be missed. Set to False to keep launch findings in
# the panel log only. Being up to date, or simply offline, never pops
# anything either way.
UPDATE_STARTUP_DIALOG = True

import base64
import hashlib
import importlib.machinery
import json
import importlib.util
import os
from difflib import SequenceMatcher
import re
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
import unicodedata
import urllib.error
import urllib.request
import zlib

# ---------------------------------------------------------------------------
# Connect to Resolve / Fusion.
#
# Layered bootstrap, because "import DaVinciResolveScript" isn't
# available on every install (this machine's original scripts loaded
# fusionscript.so directly for exactly this reason):
#   1. use the `bmd` object Resolve injects into menu scripts, if any
#   2. plain import of DaVinciResolveScript
#   3. add the standard Modules folders to sys.path, retry the import
#   4. last resort: load fusionscript.so directly (RESOLVE_SCRIPT_LIB
#      or the default app path)
# ---------------------------------------------------------------------------

def _load_bmd():
    try:
        import DaVinciResolveScript as mod
        return mod
    except ImportError:
        pass

    candidates = [
        os.path.join(os.environ.get("RESOLVE_SCRIPT_API", ""), "Modules"),
        "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules",
        os.path.expanduser(
            "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"
        ),
    ]
    for path in candidates:
        if path and os.path.isdir(path) and path not in sys.path:
            sys.path.append(path)
    try:
        import DaVinciResolveScript as mod
        return mod
    except ImportError:
        pass

    lib_path = os.environ.get("RESOLVE_SCRIPT_LIB") or (
        "/Applications/DaVinci Resolve/DaVinci Resolve.app"
        "/Contents/Libraries/Fusion/fusionscript.so"
    )
    if os.path.isfile(lib_path):
        loader = importlib.machinery.ExtensionFileLoader("fusionscript", lib_path)
        spec = importlib.util.spec_from_loader("fusionscript", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        if hasattr(mod, "scriptapp"):
            return mod

    raise RuntimeError(
        "Could not locate Resolve's scripting module -- checked the"
        " DaVinciResolveScript import, the standard Modules folders, and"
        " fusionscript.so inside the Resolve app."
    )


try:
    bmd  # noqa: B018 -- injected by Resolve when run from the Scripts menu
except NameError:
    bmd = _load_bmd()

try:
    resolve  # noqa: B018 -- also injected on most installs
except NameError:
    resolve = bmd.scriptapp("Resolve")

fusion = resolve.Fusion()
project_manager = resolve.GetProjectManager()
print("[Infinite Forms] connected to Resolve")


try:
    PLUGIN_FILE_PATH = os.path.abspath(__file__)
except Exception:
    PLUGIN_FILE_PATH = os.path.expanduser(
        "~/Library/Application Support/Blackmagic Design/DaVinci Resolve"
        "/Fusion/Scripts/Utility/infinite_forms_plugin.py")


def _ensure_user_site_packages():
    """pip --user installs (python-docx) land in the user site-packages
    folder, but Resolve's embedded Python doesn't include that folder on
    its import path on every machine. Add it when it exists -- harmless
    where it's already present."""
    candidates = []
    try:
        import site
        candidates.append(site.getusersitepackages())
    except Exception:
        pass
    version_tag = f"{sys.version_info.major}.{sys.version_info.minor}"
    candidates.append(os.path.expanduser(
        f"~/Library/Python/{version_tag}/lib/python/site-packages"))
    for path in candidates:
        if path and os.path.isdir(path) and path not in sys.path:
            sys.path.insert(0, path)


_ensure_user_site_packages()

ui = fusion.UIManager
disp = bmd.UIDispatcher(ui)


def get_context():
    """Re-fetch project/timeline/media pool on every click, so the panel
    always acts on whatever is currently open in Resolve -- not whatever
    was open when the panel first launched."""
    project = project_manager.GetCurrentProject()
    if not project:
        return None, None, None
    timeline = project.GetCurrentTimeline()
    media_pool = project.GetMediaPool()
    return project, timeline, media_pool


# ---------------------------------------------------------------------------
# Config -- camera audio replace (from Replace_Camera_Audio.py)
# ---------------------------------------------------------------------------
AUDIO_VIDEO_TRACK_INDEX = 1
AUDIO_DEST_TRACK_NAME = "CAM RESTORE (mono)"
AUDIO_DEST_TRACK_TYPE = "mono"
AUDIO_ONLY_IF_NO_LINKED_AUDIO = True
AUDIO_LINK_RESTORED_AUDIO = True
AUDIO_DRY_RUN = False

# ---------------------------------------------------------------------------
# Config -- Writer's Reel location lower thirds (from
# create_neighbourhood_lower_thirds.py)
# ---------------------------------------------------------------------------
LT_SOURCE_VIDEO_TRACKS = [1, 2, 3, 4]   # read clips from V1-V4
LT_TITLE_VIDEO_TRACK = 5                 # stamp titles on V5, above them all
LT_TITLE_TEMPLATE_NAME = "TM_LOWER_LEFT_THIRD_TEMPLATE"
LT_TEXT_TOOL_NAME = "Template"
LT_GENERATED_TITLE_PREFIX = "AUTO_NEIGHBOURHOOD_LT__"
LT_UPDATE_EXISTING_GENERATED_TITLES = True
LT_DRY_RUN = False
LT_DEBUG_TEXT_TOOLS = False

# ---------------------------------------------------------------------------
# New-timeline settings -- applied to every timeline the toolbox creates
# (Writer's Reel Layout). Format and color fields are confirmed against Resolve's
# scripting API; a few obscure Monitor/Output fields aren't reliably
# documented, so they're left out until verified against a real
# GetSetting() dump rather than guessed at.
# ---------------------------------------------------------------------------
TIMELINE_SETTINGS = {
    # Must be set FIRST: new timelines default to "Use Project Settings",
    # and resolution/framerate keys silently fail until it's disabled.
    "useCustomSettings": "1",

    "timelineResolutionWidth": "3840",
    "timelineResolutionHeight": "2160",
    "timelineFrameRate": "29.97",
    "timelinePixelAspectRatio": "square",  # confirmed via real run log

    "colorScienceMode": "davinciYRGB",
    "colorSpaceTimeline": "DaVinci WG/Intermediate",
    "colorSpaceOutput": "Rec.709-A",
}


# ---------------------------------------------------------------------------
# Config -- client colour groups. The .drx files are grades exported from
# a Gallery still (right-click a still > Export -- the .drx lands next to
# the image file). Fill in the real paths; empty string skips the
# clip-grade step and only does group assignment + settings check.
#
# Pre/post-clip GROUP grades can't be authored via the API -- they're
# per-project, set up once by a colorist (ideally in the template project
# your jobs start from). Assigning clips to the group inherits them
# automatically. If a group is missing here, it gets created empty and
# the log says the pre/post grades still need their one-time setup.
# ---------------------------------------------------------------------------
CLIENT_COLOR_PRESETS = {
    "EXPEDIA": {
        "group_name": "CRM - Expedia",
        "drx_path": "",  # no clip-grade still exists yet -- step is skipped
    },
    "SKYSCANNER": {
        "group_name": "CRM - Skyscanner",
        "drx_path": "",  # no clip-grade still exists yet -- step is skipped
    },
}

# ---------------------------------------------------------------------------
# Config -- standard track layout. Missing tracks are created so the
# full layout always exists; audio tracks are created as the subtype
# given per track ("mono"/"stereo").
# ---------------------------------------------------------------------------
VIDEO_TRACK_NAMES = {
    1: "VIDEO A",
    2: "VIDEO B",
    3: "GRAPHICS",
}

AUDIO_TRACK_NAMES = {
    1: ("CAM AUDIO", "mono"),
    2: ("MUSIC 1", "stereo"),
    3: ("MUSIC 2", "stereo"),
    4: ("TEMP VO", "mono"),
    5: ("HUMAN VO", "mono"),
    6: ("SFX 1", "stereo"),
    7: ("SFX 2", "stereo"),
    8: ("MASTER", "stereo"),
}


# ---------------------------------------------------------------------------
# Panel theme -- QSS matching the Infinite Forms mockup (forest green +
# brass/gold). UIManager passes unknown properties through to Qt on most
# builds; where StyleSheet isn't honoured, the panel simply stays plain
# and everything still works.
# ---------------------------------------------------------------------------
PANEL_QSS = """
QWidget { background-color: #15221A; color: #E7E3D3; font-size: 13px; }
QPushButton {
    background-color: #1C2B21; color: #C4A253;
    border: 1px solid #8C7238; border-radius: 6px; padding: 8px 12px;
}
QPushButton:hover { border-color: #C4A253; background-color: #223327; }
QPushButton:disabled { color: #5E6B5F; border-color: #2B3E30; }
QComboBox, QLineEdit, QTextEdit {
    background-color: #0E1710; color: #E7E3D3;
    border: 1px solid #2B3E30; border-radius: 4px; padding: 4px 6px;
}
QLabel { background: transparent; }
"""

# Optional custom texture: set an image path and it tiles behind the
# panel and every dialog (depends on this build honouring stylesheets
# at all -- same caveat as the colour theme).
PANEL_TEXTURE_PATH = ""  # e.g. "/Users/you/Pictures/panel_texture.png"
if PANEL_TEXTURE_PATH and os.path.isfile(PANEL_TEXTURE_PATH):
    PANEL_QSS += (
        '\nQWidget#AutomationPanel, QWidget {'
        f' background-image: url("{PANEL_TEXTURE_PATH}");'
        ' background-repeat: repeat; }'
    )

HEADER_HTML = (
    '<div align="center">'
    '<span style="color:#C4A253; font-size:24px; font-family:Georgia,serif;'
    ' letter-spacing:6px;"><b>INFINITE FORMS</b></span><br>'
    '<span style="color:#8A9384; font-size:10px; letter-spacing:3px;">'
    'TOOLS TO WORK SMARTER, NOT HARDER</span></div>'
)


def section_label(text):
    return ui.Label({
        "Text": f'<span style="color:#C4A253; font-size:11px;'
                f' letter-spacing:2px;"><b>{text.upper()}</b></span>'
    })


def apply_panel_style(window):
    """Best-effort theming -- harmless no-op on builds that ignore it."""
    try:
        window.StyleSheet = PANEL_QSS
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Window layout -- rebuildable, so Pin (always-on-top) can recreate it.
# Buttons are listed alphabetically by feature name.
# ---------------------------------------------------------------------------
PANEL = {"collapsed": False, "pinned": False}
win = None
items = None

PANEL_FULL_SIZE = [480, 900]
PANEL_COLLAPSED_SIZE = [480, 84]


def build_main_panel():
    """(Re)create the main panel window. Globals win/items always point
    at the current instance, so log() and handlers keep working across
    rebuilds (used by the Pin toggle)."""
    global win, items

    props = {
        "ID": "AutomationPanel",
        "WindowTitle": "Infinite Forms",
        "Geometry": [100, 100] + (PANEL_COLLAPSED_SIZE if PANEL["collapsed"]
                                  else PANEL_FULL_SIZE),
        "StyleSheet": PANEL_QSS,
    }
    if PANEL["pinned"]:
        props["WindowFlags"] = {"Window": True, "WindowStaysOnTopHint": True}

    new_win = disp.AddWindow(
        props,
        [
            ui.VGroup(
                {"Spacing": 10},
                [
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.Label({"Text": HEADER_HTML, "Weight": 1}),
                    ] + ([
                        ui.Button({"ID": "BtnUpdate",
                                   "Text": f"Update ({UPDATE_STATE['remote']})",
                                   "Weight": 0}),
                    ] if UPDATE_STATE["available"] else []) + [
                        ui.Button({"ID": "BtnPin",
                                   "Text": "Unpin" if PANEL["pinned"] else "Pin",
                                   "Weight": 0}),
                        ui.Button({"ID": "BtnCollapse",
                                   "Text": "+" if PANEL["collapsed"] else "\u2013",
                                   "Weight": 0}),
                    ]),
                    ui.VGroup(
                        {"ID": "PanelBody", "Spacing": 10},
                        [
                            ui.Button({"ID": "BtnLowerThirds", "Text": "Auto Lower Thirds"}),
                            ui.Button({"ID": "BtnBinFinder", "Text": "Bin Finder"}),
                            ui.Button({"ID": "BtnClipCount", "Text": "Clip Count"}),
                            ui.Button({"ID": "BtnColourCrossCheck", "Text": "Colour Cross Check"}),
                            ui.Button({"ID": "BtnApplyClientColor", "Text": "Colour Grading Prep"}),
                            ui.Button({"ID": "BtnPhotogFolders", "Text": "Create Photographer Folders"}),
                            ui.Button({"ID": "BtnExportStems", "Text": "Export Stems"}),
                            ui.Button({"ID": "BtnMatchGrades", "Text": "Match Grades"}),
                            ui.Button({"ID": "BtnRenameTracks", "Text": "Rename Video & Audio Tracks"}),
                            ui.Button({"ID": "BtnAudioSync", "Text": "Replace Camera Audio"}),
                            ui.Button({"ID": "BtnSubtitles", "Text": "Script to Subtitles"}),
                            ui.Button({"ID": "BtnSortShootNotes", "Text": "Sort by Shoot Notes"}),
                            ui.Button({"ID": "BtnSortOldFootage", "Text": "Sort Old Footage"}),
                            ui.Button({"ID": "BtnWritersReel", "Text": "Writer's Reel Layout"}),
                            ui.TextEdit({"ID": "Log", "ReadOnly": True,
                                         "Text": "Ready.\n", "Weight": 1}),
                            # Footer: which build this is, and a manual
                            # update check. Sits below the log so it never
                            # competes with the feature buttons for
                            # attention.
                            ui.HGroup({"Spacing": 6, "Weight": 0}, [
                                ui.Label({
                                    "ID": "BuildLabel",
                                    "Text": BUILD_LABEL_HTML,
                                    "Weight": 1,
                                }),
                                ui.Button({"ID": "BtnCheckUpdate",
                                           "Text": "Check for Update",
                                           "Weight": 0}),
                            ]),
                        ],
                    ),
                ],
            )
        ],
    )

    win = new_win
    items = win.GetItems()
    _flush_log_widget()

    # Preemptive no-op handlers for chatty widget events, so nothing the
    # Log box (or anything else) emits can reach the dispatcher
    # unregistered and trigger KeyError: 'On'.
    def _noop(_ev=None):
        pass
    for event_name in ("TextChanged",):
        try:
            setattr(win.On.Log, event_name, _noop)
        except Exception:
            pass

    win.On.AutomationPanel.Close = on_close
    if UPDATE_STATE["available"]:
        try:
            win.On.BtnUpdate.Clicked = panel_action(on_apply_update, 'Update')
        except Exception:
            pass
    win.On.BtnPin.Clicked = guard(on_toggle_pin)
    win.On.BtnCollapse.Clicked = guard(on_toggle_collapse)
    win.On.BtnCheckUpdate.Clicked = panel_action(on_check_for_update, 'Check for Update')
    win.On.BtnAudioSync.Clicked = panel_action(on_audio_sync, 'Replace Camera Audio')
    win.On.BtnLowerThirds.Clicked = panel_action(on_lower_thirds, 'Auto Lower Thirds')
    win.On.BtnApplyClientColor.Clicked = panel_action(on_apply_client_color, 'Colour Grading Prep')
    win.On.BtnMatchGrades.Clicked = panel_action(on_match_grades, 'Match Grades')
    win.On.BtnColourCrossCheck.Clicked = panel_action(on_colour_cross_check, 'Colour Cross Check')
    win.On.BtnPhotogFolders.Clicked = panel_action(on_create_photographer_folders, 'Create Photographer Folders')
    win.On.BtnRenameTracks.Clicked = panel_action(on_rename_tracks, 'Rename Video & Audio Tracks')
    win.On.BtnSortShootNotes.Clicked = panel_action(on_sort_shoot_notes, 'Sort by Shoot Notes')
    win.On.BtnSortOldFootage.Clicked = panel_action(on_sort_old_footage, 'Sort Old Footage')
    win.On.BtnWritersReel.Clicked = panel_action(on_writers_reel, "Writer's Reel Layout")
    win.On.BtnExportStems.Clicked = panel_action(on_export_stems, 'Export Stems')
    win.On.BtnSubtitles.Clicked = panel_action(on_script_to_subtitles, 'Script to Subtitles')
    win.On.BtnBinFinder.Clicked = panel_action(on_bin_finder, 'Bin Finder')
    win.On.BtnClipCount.Clicked = panel_action(on_clip_count, 'Clip Count')

    apply_panel_style(win)
    _apply_collapse_state()
    win.Show()
    print("[Infinite Forms] panel constructed")
    return win


def _apply_collapse_state():
    try:
        items["PanelBody"].Hidden = PANEL["collapsed"]
    except Exception:
        pass
    try:
        win.Resize(PANEL_COLLAPSED_SIZE if PANEL["collapsed"] else PANEL_FULL_SIZE)
        win.RecalcLayout()
    except Exception:
        pass
    try:
        items["BtnCollapse"].Text = "+" if PANEL["collapsed"] else "\u2013"
    except Exception:
        pass


def on_toggle_collapse(_ev=None):
    """Resize() is a no-op on this build, so collapsing rebuilds the
    window with the small geometry baked in -- the same (proven)
    mechanism Pin uses."""
    PANEL["collapsed"] = not PANEL["collapsed"]
    old_win = win
    try:
        old_win.Hide()
    except Exception:
        pass
    build_main_panel()


def on_toggle_pin(_ev=None):
    """Always-on-top needs window flags, which only apply at creation on
    this toolkit -- so pinning rebuilds the panel with the flag set."""
    PANEL["pinned"] = not PANEL["pinned"]
    old_win = win
    try:
        old_win.Hide()
    except Exception:
        pass
    build_main_panel()
    log("Panel pinned on top." if PANEL["pinned"] else "Panel unpinned.")


LOG_LINES = ["Ready."]
_LOG_WIDGET_HOLD = {"depth": 0}


def _flush_log_widget():
    try:
        items["Log"].Text = "\n".join(LOG_LINES) + "\n"
    except Exception:
        pass  # console print still has the full trail


def hold_log_widget():
    """Writing to the log widget emits an event owned by the MAIN
    dispatcher; if a nested dialog's dispatcher is running, that event
    crashes it (KeyError: 'On') -- and logging the crash writes to the
    log again, feeding an infinite error loop. So while any blocking
    dialog is open, log() buffers only; the widget updates on release."""
    _LOG_WIDGET_HOLD["depth"] += 1


def release_log_widget():
    _LOG_WIDGET_HOLD["depth"] = max(0, _LOG_WIDGET_HOLD["depth"] - 1)
    if _LOG_WIDGET_HOLD["depth"] == 0:
        _flush_log_widget()


def log(message):
    """Append a line to the on-panel log box, and print it too, so
    Workspace > Console shows the same trail. The log is kept in Python
    and only ever written to the widget -- reading .Text back returns
    None on some Resolve builds, which breaks string appends."""
    LOG_LINES.append(str(message))
    print(message)
    if _LOG_WIDGET_HOLD["depth"] == 0:
        _flush_log_widget()


def guard(handler):
    """Wrap a UI event handler so an exception logs a traceback instead
    of unwinding the event loop -- an uncaught error in any handler
    otherwise kills the whole panel (every window vanishes)."""
    def wrapped(ev=None):
        try:
            return handler(ev)
        except Exception:
            log(f"Error in {getattr(handler, '__name__', 'handler')}:\n"
                f"{traceback.format_exc()}")
    return wrapped


PANEL_BUTTON_IDS = (
    "BtnLowerThirds", "BtnBinFinder", "BtnClipCount", "BtnColourCrossCheck",
    "BtnApplyClientColor", "BtnPhotogFolders", "BtnExportStems",
    "BtnMatchGrades", "BtnRenameTracks", "BtnAudioSync", "BtnSubtitles",
    "BtnSortShootNotes", "BtnSortOldFootage", "BtnWritersReel", "BtnCheckUpdate", "BtnUpdate",
    "BtnPin", "BtnCollapse")
BUILD_LABEL_HTML = (f'<span style="color:#8A9384; font-size:10px;'
                    f' letter-spacing:1px;">BUILD {BUILD_TAG}</span>')
BUSY_LABEL_HTML = ('<span style="color:#E0A030; font-size:10px;'
                   ' letter-spacing:1px;">BUSY - WINDOW MAY BE BEHIND RESOLVE'
                   '</span>')


def _panel_busy(busy):
    """Grey the panel's buttons out while a tool is running or has one of
    its windows open, and say so in the footer. A click on the panel goes
    nowhere while that is the case (the open window's loop owns the
    events), and with live-looking buttons and the window sitting behind
    Resolve that is indistinguishable from a dead panel."""
    for wid in PANEL_BUTTON_IDS:
        try:
            items[wid].Enabled = not busy
        except Exception:
            pass                    # BtnUpdate only exists when there's an update
    try:
        items["BuildLabel"].Text = BUSY_LABEL_HTML if busy else BUILD_LABEL_HTML
    except Exception:
        pass


def panel_action(handler, label):
    """What a button on the main panel runs: guard(), plus the busy state
    above, a line in the Console per click (so "I clicked and nothing
    happened" can be told apart from "the click never arrived"), and a
    reset of the log hold in case a dialog died before handing it back --
    a hold left on hides every later message, errors included."""
    run = guard(handler)

    def wrapped(ev=None):
        print(f"[Infinite Forms] click: {label}")
        _panel_busy(True)
        try:
            return run(ev)
        finally:
            if _LOG_WIDGET_HOLD["depth"]:
                _LOG_WIDGET_HOLD["depth"] = 0
            _panel_busy(False)
            _flush_log_widget()
            print(f"[Infinite Forms] done: {label}")
    return wrapped


EARLIER_COPY_WINDOWS = (
    "ReportDlg", "SummaryDlg", "ConfirmDlg", "SubsDlg", "ColourDlg",
    "MatchGradesDlg", "LimesDlg", "PhotogDlg", "ClipCountDlg", "SortDlg", "OldFootageDlg",
    "StemsDlg", "WRDlg", "XCPickerDlg", "XCProgressDlg", "XCReviewDlg",
    "XCSelectDlg", "UpdateChoiceDlg")


def check_for_earlier_copy():
    """A copy of this panel that was launched earlier and never finished
    (typically: one of its windows was left open and has slipped behind
    Resolve) is still running inside Resolve. Say so, and pull whatever
    windows it has open to the front so they can be closed. Windows made
    by a script go when that script ends, so finding the panel here means
    an earlier run is still alive."""
    try:
        if not ui.FindWindow("AutomationPanel"):
            return
    except Exception:
        return
    raised = []
    for wid in EARLIER_COPY_WINDOWS:
        try:
            other = ui.FindWindow(wid)
            if other:
                other.Show()
                other.Raise()
                raised.append(wid)
        except Exception:
            pass
    log("Heads up: an earlier copy of Infinite Forms is still running in Resolve.")
    if raised:
        log("  It had a window open, which is now at the front: close it, then"
            " close the other panel.")
    else:
        log("  Close the other panel so there is only one.")
    log("  If the buttons here don't respond, quit and reopen Resolve.")


def log_quiet(message):
    """Log to the Python buffer + Console only -- never the widget.
    Used inside dispatcher-error handling, where a widget write could
    emit the very kind of event that caused the error."""
    LOG_LINES.append(str(message))
    print(message)


def run_loop_resilient(dispatcher, context=""):
    """Run a dispatcher loop, surviving errors thrown inside Resolve's
    OWN event dispatch (e.g. KeyError: 'On' when a widget emits an event
    nothing registered for). Such errors otherwise collapse every window.

    Stray-event KeyErrors are BENIGN and proportional to how much was
    logged before a nested dialog opened -- a long report queues dozens.
    They are absorbed silently (one summary line at the end) and only a
    very high ceiling guards against a genuinely stuck loop. Real errors
    keep the strict cap."""
    failures = 0
    strays = 0
    while True:
        try:
            dispatcher.RunLoop()
            if strays:
                log_quiet(f"(absorbed {strays} stray dispatcher event(s)"
                          f"{f' in {context}' if context else ''})")
            return
        except KeyError as e:
            if e.args == ("On",):
                strays += 1
                if strays >= 500:
                    log_quiet("Stray-event storm -- closing this loop.")
                    return
                continue
            failures += 1
            log_quiet(f"Dispatcher error{f' in {context}' if context else ''}"
                      f" (resumed):\n{traceback.format_exc()}")
            if failures >= 25:
                log_quiet("Too many dispatcher errors -- closing this loop.")
                return
        except Exception:
            failures += 1
            log_quiet(f"Dispatcher error{f' in {context}' if context else ''}"
                      f" (resumed):\n{traceback.format_exc()}")
            if failures >= 25:
                log_quiet("Too many dispatcher errors -- closing this loop.")
                return


# ---------------------------------------------------------------------------
# Camera audio replace -- helpers
# ---------------------------------------------------------------------------
def ensure_audio_track(target_timeline):
    audio_count = target_timeline.GetTrackCount("audio")
    for i in range(1, audio_count + 1):
        try:
            if target_timeline.GetTrackName("audio", i) == AUDIO_DEST_TRACK_NAME:
                return i
        except Exception:
            pass

    ok = target_timeline.AddTrack("audio", AUDIO_DEST_TRACK_TYPE)
    if not ok:
        raise RuntimeError("Could not create mono audio track.")

    new_idx = target_timeline.GetTrackCount("audio")
    try:
        target_timeline.SetTrackName("audio", new_idx, AUDIO_DEST_TRACK_NAME)
    except Exception:
        pass
    return new_idx


def has_linked_audio(video_item):
    try:
        linked = video_item.GetLinkedItems() or []
    except Exception:
        return False

    for item in linked:
        try:
            track_type, _track_index = item.GetTrackTypeAndIndex()
            if track_type == "audio":
                return True
        except Exception:
            continue
    return False


def get_clip_path(media_pool_item):
    try:
        props = media_pool_item.GetClipProperty() or {}
    except Exception:
        return ""

    for key in ["File Path", "FilePath", "File Name", "Filename", "Clip Name"]:
        value = props.get(key)
        if value:
            return value
    return ""


# ---------------------------------------------------------------------------
# Button 1 -- camera audio replace (ported from Replace_Camera_Audio.py)
# ---------------------------------------------------------------------------
def on_audio_sync(ev):
    """Processes V1 only: restores each clip's own embedded audio onto a
    dedicated mono track and links it back to the video, skipping
    anything that already has linked audio."""
    project, timeline, media_pool = get_context()
    if not timeline:
        log("No timeline open -- open a project and timeline first.")
        return

    try:
        resolve.OpenPage("edit")
    except Exception:
        pass

    video_track_count = timeline.GetTrackCount("video")
    if AUDIO_VIDEO_TRACK_INDEX > video_track_count:
        log(f"Timeline only has {video_track_count} video track(s) -- cannot process V{AUDIO_VIDEO_TRACK_INDEX}.")
        return

    dest_audio_track = ensure_audio_track(timeline)

    try:
        if timeline.GetIsTrackLocked("audio", dest_audio_track):
            log(f"Destination audio track A{dest_audio_track} is locked -- unlock it and try again.")
            return
    except Exception:
        pass

    v_items = timeline.GetItemListInTrack("video", AUDIO_VIDEO_TRACK_INDEX) or []
    log(f"Found {len(v_items)} clip(s) on V{AUDIO_VIDEO_TRACK_INDEX}.")

    restored = skipped = failed = 0

    for video_item in v_items:
        try:
            name = video_item.GetName()

            if AUDIO_ONLY_IF_NO_LINKED_AUDIO and has_linked_audio(video_item):
                skipped += 1
                log(f"Skip (already has linked audio): {name}")
                continue

            media_pool_item = video_item.GetMediaPoolItem()
            if not media_pool_item:
                skipped += 1
                log(f"Skip (no source clip): {name}")
                continue

            clip_path = get_clip_path(media_pool_item)
            record_frame = int(video_item.GetStart(False))
            source_start = int(video_item.GetSourceStartFrame())
            # endFrame is exclusive: derive it from the item's actual
            # duration so restored audio is exactly the video's length.
            # GetSourceEndFrame() here clipped the final frame.
            source_end = source_start + int(video_item.GetDuration(False))

            clip_info = {
                "mediaPoolItem": media_pool_item,
                "startFrame": source_start,
                "endFrame": source_end,
                "mediaType": 2,  # audio only
                "trackIndex": int(dest_audio_track),
                "recordFrame": record_frame,
            }

            if AUDIO_DRY_RUN:
                log(f"DRY RUN -- would restore: {name} ({clip_path})")
                restored += 1
                continue

            new_items = media_pool.AppendToTimeline([clip_info]) or []
            if not new_items:
                failed += 1
                log(f"Failed to append audio for: {name} ({clip_path})")
                continue

            if AUDIO_LINK_RESTORED_AUDIO:
                try:
                    timeline.SetClipsLinked([video_item] + new_items, True)
                except Exception:
                    pass

            restored += 1
            log(f"Restored: {name} ({clip_path})")

        except Exception:
            failed += 1
            log(f"Error on a clip:\n{traceback.format_exc()}")

    log(f"Done. Restored {restored}, skipped {skipped}, failed {failed}.")
    log(f"Audio landed on A{dest_audio_track} ({AUDIO_DEST_TRACK_NAME}).")


# ---------------------------------------------------------------------------
# Writer's Reel location lower thirds -- helpers (ported from
# create_neighbourhood_lower_thirds.py). walk_media_pool_folder() and
# media_pool_item_id() are general enough that other tools reuse them
# rather than re-walking the bin tree a second way.
# ---------------------------------------------------------------------------
def media_pool_item_id(media_pool_item):
    """A stable identity for a clip -- separate lookups of "the same"
    MediaPoolItem aren't guaranteed to be == to each other."""
    if media_pool_item is None:
        return None
    for method_name in ("GetUniqueId", "GetMediaId"):
        try:
            value = getattr(media_pool_item, method_name)()
            if value:
                return str(value)
        except Exception:
            pass
    return str(id(media_pool_item))


def timeline_item_start(item):
    return int(item.GetStart(False))


def timeline_item_duration(item):
    return int(item.GetDuration(False))


def ensure_video_track(target_timeline, track_index):
    while target_timeline.GetTrackCount("video") < track_index:
        ok = target_timeline.AddTrack("video")
        if not ok:
            raise RuntimeError(f"Could not add video track V{track_index}")


def clean_label(name):
    if not name:
        return ""
    label = name.strip()
    if label.endswith("(N)"):
        label = label[:-3].strip()
    return label


def walk_media_pool_folder(folder, path, clip_folder_map, all_clips_by_name,
                            clip_by_id=None):
    """Recursively index the whole Media Pool bin tree once: clip id ->
    full folder path, clip name -> clip (used to find the title
    template), and optionally clip id -> clip object."""
    folder_name = folder.GetName()
    current_path = path + [folder_name]

    for clip in folder.GetClipList():
        clip_id = media_pool_item_id(clip)
        if clip_id:
            clip_folder_map[clip_id] = current_path
            if clip_by_id is not None:
                clip_by_id[clip_id] = clip
        try:
            clip_name = clip.GetName()
            all_clips_by_name.setdefault(clip_name, []).append(clip)
        except Exception:
            pass

    for subfolder in folder.GetSubFolderList():
        walk_media_pool_folder(subfolder, current_path, clip_folder_map,
                                all_clips_by_name, clip_by_id)


def find_template_clip_by_name(all_clips_by_name, template_name):
    matches = all_clips_by_name.get(template_name, [])
    if not matches:
        return None
    if len(matches) > 1:
        log(f"Warning: found {len(matches)} Media Pool items named '{template_name}'. Using the first one.")
    return matches[0]


def label_from_folder_path(folder_path):
    """Find the nearest folder ending in (N) -- a neighbourhood/region
    marker -- then use the folder directly below it as the label. E.g.
    Master / Northwest (N) / Dupont Circle / TM - Photographer Name
    -> "Dupont Circle". Falls back to the clip's parent bin if no (N)
    marker exists anywhere in the path."""
    if not folder_path:
        return ""

    last_marker_index = None
    for index, folder_name in enumerate(folder_path):
        if folder_name.strip().endswith("(N)"):
            last_marker_index = index

    if last_marker_index is not None:
        candidate_index = last_marker_index + 1
        if candidate_index < len(folder_path):
            return clean_label(folder_path[candidate_index])
        return clean_label(folder_path[last_marker_index])

    if len(folder_path) >= 2:
        return clean_label(folder_path[-2])
    return clean_label(folder_path[-1])


def get_tool_name(tool):
    try:
        attrs = tool.GetAttrs()
        return attrs.get("TOOLS_Name", "")
    except Exception:
        return ""


def get_text_tools_from_comp(comp):
    found = []
    try:
        tools = comp.GetToolList(False)
    except Exception:
        return found

    for _, tool in tools.items():
        tool_name = get_tool_name(tool)
        if tool_name.startswith("MediaOut"):
            continue
        try:
            current_text = tool.GetInput("StyledText")
            found.append({"name": tool_name, "tool": tool, "current_text": current_text})
        except Exception:
            pass

    found.sort(key=lambda item: item["name"])
    return found


def print_detected_text_tools(title_name, text_tools):
    print(f"\nDetected StyledText tools for title '{title_name}':")
    if not text_tools:
        print("  No Text+ / StyledText tools found.")
    else:
        for index, item in enumerate(text_tools, start=1):
            print(f"  {index}. name='{item['name']}' current_text={item['current_text']!r}")
    print("")


def find_text_tool(text_tools):
    for item in text_tools:
        if item["name"] == LT_TEXT_TOOL_NAME:
            return item["tool"]

    if len(text_tools) == 1:
        print(f"Warning: expected Text+ node '{LT_TEXT_TOOL_NAME}', using the only detected node '{text_tools[0]['name']}'.")
        return text_tools[0]["tool"]

    print(f"\nCould not find the required Text+ node '{LT_TEXT_TOOL_NAME}'. Detected nodes:")
    for item in text_tools:
        print(f"  - {item['name']}")
    print("")
    return None


def set_textplus_text(timeline_item, label_text):
    """Set a title's Text+ field. Resolve can take a moment to expose the
    Fusion comp right after appending a title, so this retries for up to
    ~6 seconds rather than failing immediately."""
    title_name = timeline_item.GetName()
    comp = None

    for _ in range(30):
        try:
            comp_count = timeline_item.GetFusionCompCount()
            if comp_count and comp_count > 0:
                comp = timeline_item.GetFusionCompByIndex(1)
                if comp:
                    break
        except Exception:
            pass
        time.sleep(0.2)

    if not comp:
        print(f"Could not access Fusion comp for title '{title_name}'.")
        print("This usually means the template isn't a Fusion/Text+ title, or Resolve hasn't exposed the comp yet.")
        return False

    text_tools = get_text_tools_from_comp(comp)
    if LT_DEBUG_TEXT_TOOLS:
        print_detected_text_tools(title_name, text_tools)

    text_tool = find_text_tool(text_tools)
    if not text_tool:
        print_detected_text_tools(title_name, text_tools)
        return False

    try:
        text_tool.SetInput("StyledText", label_text)
        return True
    except Exception:
        print(f"Failed while setting Text+ field for '{title_name}'.")
        traceback.print_exc()
        return False


def existing_generated_titles_by_start(target_timeline, title_track):
    items_by_start = {}
    if title_track > target_timeline.GetTrackCount("video"):
        return items_by_start
    for item in target_timeline.GetItemListInTrack("video", title_track):
        try:
            name = item.GetName() or ""
            if name.startswith(LT_GENERATED_TITLE_PREFIX):
                items_by_start[timeline_item_start(item)] = item
        except Exception:
            pass
    return items_by_start


def apply_lower_third(media_pool, existing_titles, template_clip, label_text,
                       start_frame, duration, title_track):
    """Create or update ONE lower third at a timeline position -- the
    atomic operation. Anything that places a lower third calls this per
    clip/group once it has resolved a label and a position, rather than
    duplicating the Text+ mechanics."""
    title_name = LT_GENERATED_TITLE_PREFIX + label_text
    existing_title_item = existing_titles.get(start_frame)

    if existing_title_item and LT_UPDATE_EXISTING_GENERATED_TITLES:
        try:
            existing_title_item.SetName(title_name)
        except Exception:
            pass
        return set_textplus_text(existing_title_item, label_text)

    clip_info = {
        "mediaPoolItem": template_clip,
        "startFrame": 0,
        "endFrame": duration,  # frame-length fix: not duration - 1
        "trackIndex": title_track,
        "recordFrame": start_frame,
        "mediaType": 1,
    }
    new_items = media_pool.AppendToTimeline([clip_info])
    if not new_items:
        return False

    title_item = new_items[0]
    try:
        title_item.SetName(title_name)
    except Exception:
        pass

    ok = set_textplus_text(title_item, label_text)
    if ok:
        existing_titles[start_frame] = title_item
    return ok


# ---------------------------------------------------------------------------
# Confirmation dialog -- blocks until the user picks Run or Cancel, using
# its own dispatcher so the main panel loop is undisturbed.
# ---------------------------------------------------------------------------
def confirm_dialog(title, message):
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"ok": False}

    dlg = dlg_disp.AddWindow(
        {
            "ID": "ConfirmDlg",
            "WindowTitle": title,
            "Geometry": [200, 200, 420, 150],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 10},
                [
                    ui.Label({"Text": message, "WordWrap": True, "Weight": 1}),
                    ui.HGroup(
                        {"Spacing": 8, "Weight": 0},
                        [
                            ui.Button({"ID": "BtnDlgCancel", "Text": "Cancel"}),
                            ui.Button({"ID": "BtnDlgRun", "Text": "Run"}),
                        ],
                    ),
                ],
            )
        ],
    )

    def on_run(_ev):
        result["ok"] = True
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnDlgRun.Clicked = on_run
    dlg.On.BtnDlgCancel.Clicked = on_cancel
    dlg.On.ConfirmDlg.Close = on_cancel

    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "confirm dialog")
    dlg.Hide()
    release_log_widget()
    return result["ok"]


# ---------------------------------------------------------------------------
# Lower-thirds job runner. Timer-driven: one clip per tick, so the event
# loop breathes between clips -- the progress window repaints and the
# Stop button actually receives its click. (A plain loop can't do this:
# StepLoop, the usual event pump, errors when called from Python.) If
# the Timer API isn't available on this build, falls back to a
# synchronous run and says so honestly -- progress still logs, but Stop
# won't respond mid-run.
# ---------------------------------------------------------------------------
LT_JOB = {}


def lt_job_update_ui():
    total = len(LT_JOB["work"])
    done = LT_JOB["index"]
    win_items = LT_JOB["win_items"]
    filled = int(round((done / total) * 24)) if total else 24
    try:
        win_items["LTProgText"].Text = f"Stamping lower thirds... {done} / {total}"
        win_items["LTProgBar"].Text = "\u2588" * filled + "\u2591" * (24 - filled)
    except Exception:
        pass


def lt_job_finish(stopped):
    try:
        if LT_JOB.get("timer"):
            LT_JOB["timer"].Stop()
    except Exception:
        pass
    try:
        LT_JOB["win"].Hide()
    except Exception:
        pass

    c, u, s, f = (LT_JOB["created"], LT_JOB["updated"],
                  LT_JOB["skipped"], LT_JOB["failed"])
    if stopped:
        log(f"Stopped after {LT_JOB['index']} of {len(LT_JOB['work'])} clip(s)."
            f" Already-stamped titles are kept.")
    log(f"Lower thirds done. Created {c}, updated {u}, skipped {s}, failed {f}.")
    LT_JOB.clear()


def lt_job_step(_ev=None):
    if not LT_JOB:
        return
    if LT_JOB["cancel"]:
        lt_job_finish(stopped=True)
        return

    work = LT_JOB["work"]
    if LT_JOB["index"] >= len(work):
        lt_job_finish(stopped=False)
        return

    source_name, label_text, start_frame, duration = work[LT_JOB["index"]]
    was_existing = start_frame in LT_JOB["existing_titles"]
    try:
        ok = apply_lower_third(
            LT_JOB["media_pool"], LT_JOB["existing_titles"],
            LT_JOB["template_clip"], label_text,
            start_frame, duration, LT_TITLE_VIDEO_TRACK,
        )
    except Exception:
        ok = False
        log(f"Error on {source_name}:\n{traceback.format_exc()}")

    if ok:
        if was_existing:
            LT_JOB["updated"] += 1
            log(f"Updated: {source_name} -> {label_text}")
        else:
            LT_JOB["created"] += 1
            log(f"Created: {source_name} -> {label_text}")
    else:
        LT_JOB["failed"] += 1
        log(f"Failed: {source_name} -> {label_text}")

    LT_JOB["index"] += 1
    lt_job_update_ui()


def lt_job_start(media_pool, template_clip, existing_titles, work, skipped):
    LT_JOB.clear()
    LT_JOB.update({
        "media_pool": media_pool,
        "template_clip": template_clip,
        "existing_titles": existing_titles,
        "work": work,
        "index": 0,
        "created": 0,
        "updated": 0,
        "skipped": skipped,
        "failed": 0,
        "cancel": False,
        "timer": None,
    })

    prog = disp.AddWindow(
        {
            "ID": "LTProgress",
            "WindowTitle": "Auto Lower Thirds",
            "Geometry": [220, 220, 380, 130],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"ID": "LTProgText", "Text": "Starting..."}),
                    ui.Label({"ID": "LTProgBar", "Text": ""}),
                    ui.Button({"ID": "BtnLTStop", "Text": "Stop"}),
                ],
            )
        ],
    )
    LT_JOB["win"] = prog
    LT_JOB["win_items"] = prog.GetItems()

    def on_stop(_ev):
        if LT_JOB:
            LT_JOB["cancel"] = True

    prog.On.BtnLTStop.Clicked = on_stop
    prog.On.LTProgress.Close = on_stop
    prog.Show()
    lt_job_update_ui()

    # Real-world testing showed the ui.Timer path creates a timer whose
    # tick events never arrive on this build -- the job window appeared
    # and nothing happened. So the job now runs synchronously: every
    # clip's progress is written to the labels and the log as it goes
    # (the log prints to the Console live regardless of repaints). The
    # Stop button is best-effort only: on builds that don't process
    # events mid-run, it won't respond until the job finishes.
    log("Processing... (progress prints to the Console live; the Stop"
        " button may not respond until done on this build)")
    while LT_JOB and LT_JOB["index"] < len(LT_JOB["work"]) and not LT_JOB["cancel"]:
        lt_job_step()
    if LT_JOB:
        lt_job_finish(stopped=bool(LT_JOB.get("cancel")))


# ---------------------------------------------------------------------------
# Button 2 -- Writer's Reel location lower thirds (ported from
# create_neighbourhood_lower_thirds.py)
# ---------------------------------------------------------------------------
def on_lower_thirds(ev):
    """Walks V1, derives each clip's neighbourhood label from its Media
    Pool folder path, and stamps or updates a lower third on V3 above it
    from the TM_LOWER_LEFT_THIRD_TEMPLATE clip. Confirms the target
    timeline before starting (this modifies the timeline and can take a
    while), then runs as a stoppable progress job."""
    if LT_JOB:
        log("Auto Lower Thirds is already running.")
        return

    project, timeline, media_pool = get_context()
    if not timeline:
        log("No timeline open -- open a project and timeline first.")
        return

    if not confirm_dialog(
        "Auto Lower Thirds",
        f"Run Auto Lower Thirds on '{timeline.GetName()}'?\n\n"
        f"This stamps a title above every labelled clip and can take a"
        f" while. It can be stopped part-way, but titles already stamped"
        f" will remain.",
    ):
        log("Auto Lower Thirds cancelled.")
        return

    try:
        resolve.OpenPage("edit")
    except Exception:
        pass

    ensure_video_track(timeline, LT_TITLE_VIDEO_TRACK)

    root_folder = media_pool.GetRootFolder()
    clip_folder_map = {}
    all_clips_by_name = {}
    walk_media_pool_folder(root_folder, [], clip_folder_map, all_clips_by_name)

    template_clip = find_template_clip_by_name(all_clips_by_name, LT_TITLE_TEMPLATE_NAME)
    if not template_clip:
        log(f"Could not find a Media Pool clip named '{LT_TITLE_TEMPLATE_NAME}'.")
        log("Create a Text+ title, drag it into the Media Pool, and name it exactly that.")
        return

    existing_titles = existing_generated_titles_by_start(timeline, LT_TITLE_VIDEO_TRACK)

    # Build the full worklist up front (fast, read-only), so the job
    # runner knows the total for the progress bar before touching
    # anything.
    work = []
    skipped = 0

    for source_track in LT_SOURCE_VIDEO_TRACKS:
        if source_track > timeline.GetTrackCount("video"):
            continue

        for source_item in timeline.GetItemListInTrack("video", source_track):
            source_name = source_item.GetName()

            try:
                media_item = source_item.GetMediaPoolItem()
            except Exception:
                media_item = None

            if not media_item:
                skipped += 1
                log(f"Skip (no Media Pool item): {source_name}")
                continue

            folder_path = clip_folder_map.get(media_pool_item_id(media_item))
            label_text = label_from_folder_path(folder_path) if folder_path else ""

            if not label_text:
                skipped += 1
                log(f"Skip (no folder label found): {source_name}")
                continue

            start_frame = timeline_item_start(source_item)
            duration = timeline_item_duration(source_item)

            if duration <= 0:
                skipped += 1
                log(f"Skip (invalid duration): {source_name}")
                continue

            if LT_DRY_RUN:
                log(f"DRY RUN -- would stamp '{label_text}' at frame {start_frame}: {source_name}")
                continue

            work.append((source_name, label_text, start_frame, duration))

    if not work:
        log(f"Nothing to do ({skipped} clip(s) skipped).")
        return

    log(f"Auto Lower Thirds: {len(work)} clip(s) to process on"
        f" '{timeline.GetName()}'.")
    lt_job_start(media_pool, template_clip, existing_titles, work, skipped)


# ---------------------------------------------------------------------------
# Timeline settings helpers (for timelines the toolbox creates)
# ---------------------------------------------------------------------------
def dump_timeline_settings(target_timeline):
    """Print every setting on a timeline, sorted. Point this at a timeline
    that's already hand-configured the way you want (e.g. matching a
    delivery spec), then read off the exact key for any field you can't
    find documented, and add it to TIMELINE_SETTINGS above."""
    for key, value in sorted(target_timeline.GetSetting().items()):
        print(f"{key}: {value}")


def verify_and_fix_timeline_settings(target_timeline, settings):
    """Check each setting against its expected value and only write the
    ones that differ, logging what was already right, what got fixed,
    and what refused to change."""
    for key, value in settings.items():
        try:
            current = target_timeline.GetSetting(key)
        except Exception:
            current = None
        if str(current) == str(value):
            log(f"  OK (already set): {key} = {value}")
            continue
        ok = target_timeline.SetSetting(key, str(value))
        if ok:
            log(f"  FIXED: {key}: {current} -> {value}")
        else:
            log(f"  FAILED to set: {key} = {value} (was {current})")


# ---------------------------------------------------------------------------
# Colour section -- timeline dropdown + client grade groups
# ---------------------------------------------------------------------------
def find_timeline_by_name(project, name):
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == name:
            return tl
    return None


def colour_dialog(project):
    """Blocking setup dialog for Colour Grading Prep: pick the timeline
    and the client. Returns (timeline_name, client_name) or None."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"choice": None}

    dlg = dlg_disp.AddWindow(
        {
            "ID": "ColourDlg",
            "WindowTitle": "Colour Grading Prep",
            "Geometry": [220, 220, 420, 200],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": "Timeline"}),
                    ui.ComboBox({"ID": "ColourTimelineCombo"}),
                    ui.Label({"Text": "Client"}),
                    ui.ComboBox({"ID": "ColourClientCombo"}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnColourCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnColourRun", "Text": "Run"}),
                    ]),
                ],
            )
        ],
    )

    ditems = dlg.GetItems()
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            ditems["ColourTimelineCombo"].AddItem(tl.GetName())
    for client_name in CLIENT_COLOR_PRESETS:
        ditems["ColourClientCombo"].AddItem(client_name)

    def on_run(_ev):
        tl_name = ditems["ColourTimelineCombo"].CurrentText
        client = ditems["ColourClientCombo"].CurrentText
        if tl_name and client:
            result["choice"] = (tl_name, client)
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnColourRun.Clicked = guard(on_run)
    dlg.On.BtnColourCancel.Clicked = on_cancel
    dlg.On.ColourDlg.Close = on_cancel

    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "colour dialog")
    dlg.Hide()
    release_log_widget()
    return result["choice"]


def on_apply_client_color(ev):
    """Assign every video clip on the chosen timeline to the chosen
    client's colour group (creating the group if needed), apply the
    client's clip-level .drx grade if one is configured, and verify/fix
    the timeline's format + colour settings."""
    project, _, _ = get_context()
    if not project:
        log("No project open.")
        return

    choice = colour_dialog(project)
    if not choice:
        log("Colour Grading Prep cancelled.")
        return
    timeline_name, client_name = choice

    preset = CLIENT_COLOR_PRESETS.get(client_name)
    if not preset:
        log(f"Unknown client: {client_name}")
        return

    target = find_timeline_by_name(project, timeline_name)
    if not target:
        log(f"Timeline '{timeline_name}' not found.")
        return

    project.SetCurrentTimeline(target)
    log(f"Applying {client_name} colour setup to '{timeline_name}'...")

    # --- Find or create the colour group -------------------------------
    group_name = preset["group_name"]
    group = None
    for existing in project.GetColorGroupsList() or []:
        try:
            if existing.GetName() == group_name:
                group = existing
                break
        except Exception:
            pass

    if group is None:
        group = project.AddColorGroup(group_name)
        if group:
            log(f"Created colour group '{group_name}'. NOTE: its pre/post-clip"
                f" group grades are empty -- they need their one-time manual"
                f" setup (the API can't author group node trees).")
        else:
            log(f"Could not create colour group '{group_name}'.")
            return
    else:
        log(f"Using existing colour group '{group_name}' (pre/post grades"
            f" already on it will apply to everything assigned).")

    # --- Assign every video clip on every track -------------------------
    assigned = skipped = 0
    clips_for_grade = []
    for track_index in range(1, target.GetTrackCount("video") + 1):
        for item in target.GetItemListInTrack("video", track_index) or []:
            name = item.GetName() or ""
            # Generated lower-third titles aren't camera footage --
            # keep them out of the client grade group.
            if name.startswith(LT_GENERATED_TITLE_PREFIX):
                skipped += 1
                continue
            try:
                if item.AssignToColorGroup(group):
                    assigned += 1
                    clips_for_grade.append(item)
                else:
                    skipped += 1
                    log(f"  Could not assign: {name}")
            except Exception:
                skipped += 1
                log(f"  Could not assign: {name}")

    log(f"Assigned {assigned} clip(s) to '{group_name}' ({skipped} skipped).")

    # --- Apply the clip-level grade from the client's .drx still --------
    drx_path = preset.get("drx_path") or ""
    if drx_path and clips_for_grade:
        try:
            ok = target.ApplyGradeFromDRX(drx_path, 0, clips_for_grade)
            if ok:
                log(f"Applied clip grade from {drx_path}")
            else:
                log(f"ApplyGradeFromDRX failed for {drx_path} -- check the"
                    f" path and that the .drx was exported from a still.")
        except Exception:
            log(f"Error applying .drx grade:\n{traceback.format_exc()}")
    elif not drx_path:
        log(f"No .drx configured for {client_name} -- skipped clip-grade"
            f" step. Set drx_path in CLIENT_COLOR_PRESETS to enable it.")

    # --- Verify / fix timeline + colour settings ------------------------
    log("Checking timeline settings...")
    verify_and_fix_timeline_settings(target, TIMELINE_SETTINGS)
    log(f"{client_name} colour setup done.")


# ---------------------------------------------------------------------------
# Script .docx reading -- shared by Script to Subtitles
# ---------------------------------------------------------------------------
# Doc-template metadata rows: never locations, never segments, never POIs.
SCRIPT_METADATA_LABELS = {
    "final seo title", "primary keyword", "script", "description",
    "hashtags", "seo title", "keywords", "meta description", "title",
    "video story", "video story headline", "notes", "media note",
    "locations", "midform script and assets",
}


def _row_metadata_label(row):
    """First-cell label of a metadata-table row ('Final SEO Title:',
    'Hashtags: 8-10 relevant...') normalised for stoplist lookup, or
    None when the row isn't a labelled metadata row."""
    try:
        first = row.cells[0].text.strip().splitlines()[0]
    except Exception:
        return None
    label = first.split(":", 1)[0]
    label = re.sub(r"[()]", " ", label)
    label = _sort_norm(label)
    return label if label in SCRIPT_METADATA_LABELS or label == "destination" \
        else None


def _iter_doc_paragraphs(doc):
    """Yield every paragraph in document order, including inside tables --
    Pages-exported scripts keep the whole script body in a table.

    Metadata-table awareness: in a labelled row (Destination:, Final SEO
    Title:, Hashtags:, ...) only the SCRIPT row's content cell is script;
    the other rows' VALUE cells are titles/keywords -- often bold, short,
    and city-named, i.e. perfect decoys for header detection -- and are
    skipped entirely. Unlabelled rows flow through untouched, so older
    templates parse exactly as before."""
    from docx.document import Document as _DocumentBody
    from docx.oxml.ns import qn
    from docx.table import Table, _Cell
    from docx.text.paragraph import Paragraph

    def walk(parent):
        parent_elm = parent.element.body if isinstance(parent, _DocumentBody) else parent._tc
        for child in parent_elm.iterchildren():
            if child.tag == qn("w:p"):
                yield Paragraph(child, parent)
            elif child.tag == qn("w:tbl"):
                for row in Table(child, parent).rows:
                    label = _row_metadata_label(row)
                    if label is None:
                        seen = set()
                        for cell in row.cells:
                            if id(cell._tc) in seen:
                                continue
                            seen.add(id(cell._tc))
                            yield from walk(cell)
                    elif label == "script":
                        # Script row: the content cell (last cell) IS the
                        # script -- parse it; skip the label cell.
                        yield from walk(row.cells[-1])
                    # any other metadata row: skipped wholesale

    yield from walk(doc)


# Letters with no Unicode decomposition: NFKD + ascii-ignore would DELETE
# them ("Hagar Qim" with a Maltese H-bar became "agar qim"). Map first.
_FOLD_TABLE = str.maketrans({
    "\u0126": "H", "\u0127": "h",      # Maltese H-bar
    "\u00df": "ss",                     # German sharp s
    "\u0141": "L", "\u0142": "l",      # Polish l-stroke
    "\u00d8": "O", "\u00f8": "o",      # Nordic o-slash
    "\u0110": "D", "\u0111": "d",      # d-stroke
    "\u00c6": "AE", "\u00e6": "ae", "\u0152": "OE", "\u0153": "oe",
    "\u0131": "i", "\u00de": "Th", "\u00fe": "th", "\u00d0": "D", "\u00f0": "d",
})


def _fold_accents(text):
    """Fold accents so non-English or accent-drifted names match their
    ascii-typed counterparts (Menilmontant matches the accented form)."""
    try:
        text = text.translate(_FOLD_TABLE)
        return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    except Exception:
        return text


# ---------------------------------------------------------------------------
# Clip helpers -- shared by Writer's Reel Layout
# ---------------------------------------------------------------------------


AUDIO_EXTENSIONS = (".wav", ".mp3", ".aif", ".aiff", ".m4a", ".flac", ".ogg")
GRAPHIC_EXTENSIONS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".psd",
                      ".exr", ".tga", ".bmp", ".gif", ".svg", ".ai")


def is_audio_clip(media_pool_item):
    """Music/VO files living in POI bins must never be treated as footage."""
    try:
        clip_type = (media_pool_item.GetClipProperty("Type") or "").lower()
        if "audio" in clip_type and "video" not in clip_type:
            return True
    except Exception:
        pass
    try:
        name = (media_pool_item.GetName() or "").lower()
        if name.endswith(AUDIO_EXTENSIONS):
            return True
    except Exception:
        pass
    return False


def is_excluded_extra(media_pool_item):
    """Extras must be real footage: no music/VO, no stills/graphics, no
    titles or generators."""
    if is_audio_clip(media_pool_item):
        return True
    try:
        clip_type = (media_pool_item.GetClipProperty("Type") or "").lower()
        if any(word in clip_type for word in ("still", "graphic", "title",
                                              "generator", "matte")):
            return True
    except Exception:
        pass
    try:
        name = (media_pool_item.GetName() or "").lower()
        if name.endswith(GRAPHIC_EXTENSIONS):
            return True
    except Exception:
        pass
    return False


def clip_frames(media_pool_item):
    try:
        return int(media_pool_item.GetClipProperty("Frames") or 0)
    except Exception:
        return 0


def unique_timeline_name(project, base_name):
    existing = {project.GetTimelineByIndex(i).GetName()
                for i in range(1, project.GetTimelineCount() + 1)
                if project.GetTimelineByIndex(i)}
    if base_name not in existing:
        return base_name
    n = 2
    while f"{base_name} {n}" in existing:
        n += 1
    return f"{base_name} {n}"


# ---------------------------------------------------------------------------
# Button -- rename video & audio tracks to the standard layout
# ---------------------------------------------------------------------------
def on_rename_tracks(ev):
    """Apply the standard track layout to the current timeline. Renames
    existing tracks and creates any that are missing, so the full layout
    (V1-V3, A1-A7) always ends up present."""
    project, timeline, media_pool = get_context()
    if not timeline:
        log("No timeline open -- open a project and timeline first.")
        return

    log(f"Applying standard track layout to '{timeline.GetName()}'...")

    renamed = created = failed = 0

    # --- Video tracks ----------------------------------------------------
    for index in sorted(VIDEO_TRACK_NAMES):
        name = VIDEO_TRACK_NAMES[index]
        while timeline.GetTrackCount("video") < index:
            if not timeline.AddTrack("video"):
                log(f"  FAILED to create video track V{index}")
                failed += 1
                break
            created += 1
        if timeline.GetTrackCount("video") < index:
            continue

        current = None
        try:
            current = timeline.GetTrackName("video", index)
        except Exception:
            pass

        if current == name:
            log(f"  OK (already named): V{index} = {name}")
        elif timeline.SetTrackName("video", index, name):
            renamed += 1
            log(f"  V{index}: {current or '(unnamed)'} -> {name}")
        else:
            failed += 1
            log(f"  FAILED to rename V{index} to {name}")

    # --- Audio tracks ----------------------------------------------------
    for index in sorted(AUDIO_TRACK_NAMES):
        name, subtype = AUDIO_TRACK_NAMES[index]
        while timeline.GetTrackCount("audio") < index:
            if not timeline.AddTrack("audio", subtype):
                log(f"  FAILED to create audio track A{index}")
                failed += 1
                break
            created += 1
        if timeline.GetTrackCount("audio") < index:
            continue

        current = None
        try:
            current = timeline.GetTrackName("audio", index)
        except Exception:
            pass

        if current == name:
            log(f"  OK (already named): A{index} = {name}")
        elif timeline.SetTrackName("audio", index, name):
            renamed += 1
            log(f"  A{index}: {current or '(unnamed)'} -> {name}")
        else:
            failed += 1
            log(f"  FAILED to rename A{index} to {name}")

    log(f"Track layout done. Renamed {renamed}, created {created}, failed {failed}.")


# ---------------------------------------------------------------------------
# Sort by Shoot Notes -- parse a shoot-notes docx into themes/POIs and
# reorganise the destination's POI bins into theme/POI folders, colouring
# clips per theme. Validated against the real London shoot notes and the
# real London bin names (including misspellings like "Greenwhich").
# ---------------------------------------------------------------------------
SORT_PARENT_FOLDER = "RAW-FILES"   # theme folders are created in here
SORT_EXTRAS_NAME = "EXTRAS"
SORT_FOLDER_COLORS = ["Blue", "Cyan", "Green", "Yellow",
                      "Orange", "Red", "Pink", "Purple"]
# Clip colours are a different palette to bin labels -- no Cyan/Red, so
# those themes use the nearest clip colour.
SORT_CLIP_COLOR = {"Blue": "Blue", "Cyan": "Teal", "Green": "Green",
                   "Yellow": "Yellow", "Orange": "Orange",
                   "Red": "Chocolate", "Pink": "Pink", "Purple": "Purple"}
# Folders that are never location bins -- straight to EXTRAS.
SORT_FOLDER_STOPLIST = {"general", "misc", "extras", "assets", "temp"}

SORT_THEME_RE = re.compile(r"^Theme\s*(\d+)\s*:\s*(.+)$", re.IGNORECASE)
SORT_POI_LABEL_RE = re.compile(r"^(POI\s*\d+\.\d+|Contingency POI)$", re.IGNORECASE)
SORT_GENERIC_WORDS = {
    "palace", "park", "parks", "museum", "market", "street", "st", "road",
    "gardens", "garden", "gallery", "house", "bridge", "square", "centre",
    "center", "hill", "lane", "town", "city", "district", "abbey", "london",
    "the", "and", "of", "at",
    # directional/civic modifiers -- shared by unrelated places ("National
    # Gallery" vs "National Theatre"), so never distinctive on their own
    "national", "royal", "east", "west", "north", "south", "central", "greater",
    # coastal/US vocabulary -- 'Dania Beach' must never match 'Fort
    # Lauderdale Beach' on the word 'beach'
    "beach", "beaches", "pier", "bay", "shore", "shores", "coast", "coastal",
    "island", "isle", "key", "keys", "harbor", "harbour", "sea", "ocean",
    "sands", "cove", "boardwalk", "promenade", "boulevard", "blvd",
    "avenue", "ave", "fort", "state", "trail",
    # Spanish/Catalan geography -- 'Placa X' must never match 'Placa Y'
    # on the word for square/beach/cove/street alone
    "placa", "plaza", "playa", "cala", "calle", "carrer", "avinguda",
    "passeig", "carretera", "cami", "port", "puerto", "mirador", "mercat",
    "mercado", "castell", "castillo", "esglesia", "iglesia", "parc",
    "parque", "jardins", "jardines", "punta", "torre", "museu", "museo",
}


def _sort_norm(name):
    n = _fold_accents(name).strip().lower()
    for suffix in ("(n)", "(r)", "(c)"):
        if n.endswith(suffix):
            n = n[: -len(suffix)].strip()
    n = re.sub(r"[\u2019']", "", n)   # apostrophes deleted: st paul's -> st pauls
    n = re.sub(r"[\-\u2013\u2014!_*\u2022]", " ", n)  # * is the permission flag
    n = re.sub(r"\b\d+\b", " ", n)  # drop numeric ID suffixes like 44304425
    n = re.sub(r"\s+", " ", n)
    return n.strip()


def _sort_title_locations(title):
    """'London Docklands (Canary Wharf/West India Quay)' -> the separate
    location names inside a POI title."""
    parts = []
    m = re.match(r"^(.*?)\((.*?)\)\s*$", title)
    inner = ""
    if m:
        title, inner = m.group(1).strip(), m.group(2)
    for chunk in re.split(r"\s+and\s+|/|,", title):
        chunk = chunk.strip()
        if chunk:
            parts.append(chunk)
    for chunk in re.split(r"\s+and\s+|/|,", inner):
        chunk = chunk.strip()
        if chunk and not chunk.lower().startswith(("murals", "street art")):
            parts.append(chunk)
    return parts


def _sort_candidate_locations(lines):
    """Location candidates from shot-suggestion bullets: 'Brick Lane:
    Capture...' prefixes and short plain lines like 'Ebor Street'.
    Over-generation is harmless -- candidates only matter if they match a
    real bin name -- but 'General...' shot descriptions are dropped so a
    'General' bin can never be claimed by a theme."""
    out = []
    for line in lines:
        line = line.strip().lstrip("*\u2022-\u2013 ").strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(("shot suggestion", "note", "other notable", "general",
                           "folder structure", "folder name", "folder:", "lat/long",
                           "location name", "located in", "sub location",
                           "sub-location", "contact", "timing consideration",
                           "permission", "name:")):
            continue
        if ":" in line:
            prefix = line.split(":", 1)[0].strip()
            if 1 <= len(prefix.split()) <= 5 and prefix[:1].isupper():
                out.append(prefix)
        else:
            head = re.split(r"\s[-\u2013\u2014]\s|\(", line)[0].strip()
            if head and 1 <= len(head.split()) <= 5 and head[:1].isupper() \
                    and not head.endswith("."):
                out.append(head)
    return out


SC_FOLDER_NAME_RE = re.compile(
    r"(?:Folder|Location)\s*Name\s*:\s*([^,)]+)", re.IGNORECASE)
SC_PERMISSION_HEADER_RE = re.compile(
    r"^permissions?\s*[-:\u2013]\s*(.+)$", re.IGNORECASE)
SC_TEMPLATE_PLACEHOLDERS = {"poi parent parent", "sst",
                            "name of location maps hyperlink"}
# Trailing prose sections: their content is never a location name. They
# end at the next structural header.
SC_PROSE_SECTION_RE = re.compile(r"^(timing consideration|notes?\s*:?\s*$|notes?\s*:)",
                                 re.IGNORECASE)
SC_STRUCTURE_RE = re.compile(
    r"^(folder structure|sub[\s-]*locations?|shot suggestions?|options\b"
    r"|permissions?\b|lat\s*/\s*long)", re.IGNORECASE)


def _sc_explicit_folders(lines):
    """Every bin name the writer stated, in document order -- the most
    authoritative candidates in the cell. Finished notes give one per
    POI and one per sub-location: 'Folder Structure: (Folder Name:
    !Musikverein, Located In: Innere Stadt (N))', 'Location Name:
    Orangery_2066'. A filled-in slash path ('Upper Barrakka Gardens /
    Valletta / Malta') contributes its first segment. Placeholders like
    'POI / Parent / Parent' and '(SST)' contribute nothing."""
    out = []
    for i, line in enumerate(lines):
        for m in SC_FOLDER_NAME_RE.finditer(line):
            # Three filled forms seen so far:
            #   Vienna:  'Folder Name: !Musikverein, Located In: X (N))'
            #   Malta:   'Folder Name: City Gate / Valletta (C) / Malta)'
            #   plain:   'Folder Name: Orangery_206686620'
            # The bin is always the part before the first ',' or '/'.
            tail = line[m.start(1):]
            name = re.split(r"[,/]", tail, 1)[0].strip()
            # drop the field's own closing ')' but keep a name's '(C)'
            while name.endswith(")") and name.count(")") > name.count("("):
                name = name[:-1].strip()
            if name and _sort_norm(name) not in SC_TEMPLATE_PLACEHOLDERS:
                out.append(name)
        if line.strip().lower().startswith("folder structure") \
                and not SC_FOLDER_NAME_RE.search(line):
            inline = line.split(":", 1)[1].strip() if ":" in line else ""
            value = inline if inline and inline.upper() != "(SST)" else (
                lines[i + 1].strip() if i + 1 < len(lines) else "")
            if "/" in value and not SC_FOLDER_NAME_RE.search(value) \
                    and _sort_norm(value.replace("/", " ")) not in SC_TEMPLATE_PLACEHOLDERS:
                first = value.split("/", 1)[0].strip()
                if first and _sort_norm(first) not in ("poi", "sst"):
                    out.append(first)
    return out


def _sc_permission_venues(lines):
    """'Permissions - Cafe Sperl' headers name the venue being shot."""
    out = []
    for line in lines:
        m = SC_PERMISSION_HEADER_RE.match(line.strip())
        if m:
            venue = m.group(1).strip()
            if venue and len(venue.split()) <= 6:
                out.append(venue)
    return out


def _sc_option_venues(lines):
    """'OPTIONS (in priority order):' lists real venues (one gets shot and
    named as the bin). Each line up to its first '(' is a candidate."""
    out, active = [], False
    for line in lines:
        t = line.strip()
        if re.match(r"^options\b", t, re.IGNORECASE):
            active = True
            continue
        if active:
            if SC_STRUCTURE_RE.match(t) or SC_PROSE_SECTION_RE.match(t):
                break
            head = t.split("(", 1)[0].strip().rstrip(":").strip()
            if head and len(head.split()) <= 8:
                out.append(head)
    return out


def _is_permission_form_line(line):
    if ":" not in line:
        return False
    return line.split(":", 1)[0].strip().lower() in PERMISSION_FORM_FIELDS


def _sc_strip_lines(lines):
    """LINE-level cleanup, because finished notes interleave: each
    sub-location carries its own Lat/Long line and its own permission
    form, and the next sub-location name follows straight after. Drops
    coordinates, permission headers and form fields, template
    placeholders, and the trailing Timing/Notes prose. Everything else
    passes through, so older notes parse as before."""
    out, in_prose = [], False
    for line in lines:
        t = line.strip()
        if SC_PROSE_SECTION_RE.match(t):
            in_prose = True
            continue
        if SC_STRUCTURE_RE.match(t):
            in_prose = False
            continue  # section headers are never locations themselves
        if in_prose or _is_permission_form_line(t):
            continue
        # final-notes metadata: SEO questions and which videos use the POI
        if re.match(r"^(q|videos?)\s*:", t, re.IGNORECASE):
            continue
        norm = _sort_norm(t.replace("/", " ").replace("[", " ").replace("]", " "))
        if norm in SC_TEMPLATE_PLACEHOLDERS:
            continue
        out.append(t)
    return out


def parse_shoot_notes(docx_path):
    """-> (destination, [{"num", "name", "pois": [{"label", "title",
    "candidates"}]}]) from the labelled two-column shoot-notes table."""
    from docx import Document

    doc = Document(docx_path)
    destination = None
    themes = []
    current_theme = None

    for table in doc.tables:
        for row in table.rows:
            c0 = row.cells[0].text.strip()
            c1 = row.cells[1].text.strip()
            if c0.lower().startswith("destination:") and not destination:
                destination = c0.splitlines()[0].split(":", 1)[1].strip()
            first_line = c0.splitlines()[0].strip() if c0 else ""

            tm = SORT_THEME_RE.match(first_line)
            if tm and c0 == c1:
                current_theme = {"num": int(tm.group(1)),
                                 "name": tm.group(2).strip(), "pois": []}
                themes.append(current_theme)
                continue

            pm = SORT_POI_LABEL_RE.match(first_line)
            if pm and current_theme is not None and c1:
                lines = [l for l in c1.splitlines() if l.strip()]
                title = lines[0].strip()
                explicit = _sc_explicit_folders(lines[1:])
                strong = explicit + [title] + _sort_title_locations(title)
                cands = (explicit
                         + _sort_title_locations(title)
                         + _sc_permission_venues(lines[1:])
                         + _sc_option_venues(lines[1:])
                         + _sort_candidate_locations(_sc_strip_lines(lines[1:])))
                seen, ordered = set(), []
                for cand in cands:
                    if cand.lower() not in seen:
                        seen.add(cand.lower())
                        ordered.append(cand)
                if _is_placeholder_title(title):
                    continue  # empty template row, not a real POI
                current_theme["pois"].append({
                    "label": first_line,
                    "title": title,
                    "candidates": ordered,
                    "strong": strong,
                    "permission": _extract_permission_note(lines),
                })
    return destination, themes


BEX_NBH_RE = re.compile(r"^Neighbou?rhood\s*(\d+)\s*:", re.IGNORECASE)
BEX_ITEM_RE = re.compile(
    r"^(Checklist\s*Item\s*\d+\.\d+|Contingency\s*Checklist\s*Items?)$",
    re.IGNORECASE)
BEX_FOLDER_RE = re.compile(r"\(.*?Folder(?:\s*name)?\s*:?\s*([^,)]+)",
                           re.IGNORECASE)


def parse_bex_shoot_notes(docx_path):
    """Expedia/BEX shoot notes -> the same (destination, themes) shape as
    the Skyscanner parser, so all matching and reporting is shared.
    BEX organises by Neighbourhood, and the writers specify the exact bin
    name inline ("Casa Batllo (Folder: Casa Batllo, NEI Eixample)") --
    that explicit folder name becomes the top matching candidate."""
    from docx import Document

    doc = Document(docx_path)
    destination = None
    themes = []
    current = None

    for table in doc.tables:
        for row in table.rows:
            c0 = row.cells[0].text.strip()
            c1 = row.cells[1].text.strip()
            if c0.lower().startswith("destination:") and not destination:
                destination = c0.splitlines()[0].split(":", 1)[1].strip()
            first_line = c0.splitlines()[0].strip() if c0 else ""

            nm = BEX_NBH_RE.match(first_line)
            if nm and c1:
                nbh_line = c1.splitlines()[0].strip()
                nbh_name = re.split(r"\s*\(", nbh_line)[0].strip()
                folder_m = BEX_FOLDER_RE.search(nbh_line)
                current = {
                    "num": int(nm.group(1)),
                    "name": nbh_name,
                    "pois": [],
                    "_nbh_folder": folder_m.group(1).strip() if folder_m else None,
                }
                themes.append(current)
                continue

            if current is not None and first_line.lower().startswith("theme"):
                theme_name = c1.splitlines()[0].strip() if c1 else ""
                if theme_name:
                    current["name"] = current["name"] + " \u2014 " + theme_name
                continue

            im = BEX_ITEM_RE.match(first_line)
            if im and current is not None and c1:
                lines = [l for l in c1.splitlines() if l.strip()]
                title_line = lines[0].strip()
                title = re.split(r"\s*\(", title_line)[0].strip()
                folder_m = BEX_FOLDER_RE.search(title_line)
                explicit = folder_m.group(1).strip() if folder_m else None
                cands = ([explicit] if explicit else []) \
                    + _sort_title_locations(title) \
                    + _sort_candidate_locations(lines[1:])
                seen, ordered = set(), []
                for cand in cands:
                    if cand and cand.lower() not in seen:
                        seen.add(cand.lower())
                        ordered.append(cand)
                if first_line.lower().startswith("contingency"):
                    label = "Contingency Checklist Item"
                else:
                    label = "Item " + re.search(r"(\d+\.\d+)", first_line).group(1)
                if _is_placeholder_title(title or title_line):
                    continue  # empty template row, not a real item
                current["pois"].append({
                    "label": label,
                    "title": title or title_line,
                    "candidates": ordered,
                    "strong": ([explicit] if explicit else []) + [title or title_line],
                    "permission": _extract_permission_note(lines),
                })
    return destination, themes


# Tokens of the CURRENT destination ("Vienna", "Los Angeles") -- set per
# sort run so "Vienna Concert House" can never token-match "Vienna
# Operahouse" on the city name alone.
SORT_EXTRA_GENERIC = set()


def _sort_distinctive_tokens(name):
    return {w for w in _sort_norm(name).split()
            if len(w) >= 4 and w not in SORT_GENERIC_WORDS
            and w not in SORT_EXTRA_GENERIC}


PLACEHOLDER_TITLES = {
    "name of poi", "name of poi item", "name of item", "name of location",
    "lorem ipsum", "lorum ipsum", "tbc", "tbd", "poi name", "item name",
}


def _is_placeholder_title(title):
    return _sort_norm(title.replace("/", " ")) in PLACEHOLDER_TITLES


PERMISSION_FORM_FIELDS = ("name", "contact", "contact email", "email",
                          "phone", "appointment date", "appointment time",
                          "access notes", "status")


def _extract_permission_note(lines):
    """First meaningful permission line from a POI/checklist cell --
    either a sentence containing 'permission', or the line following a
    bare 'Permissions' label. The newer Skyscanner template puts a FORM
    under a bare 'Permissions' header (Name: / Contact email: /
    Appointment Date: ...): only FILLED fields are reported, and an empty
    form means no permission note at all."""
    for i, line in enumerate(lines):
        t = line.strip()
        low = t.lower()
        if "permission" not in low:
            continue
        if re.match(r"^permissions?\s*$", low):
            filled, saw_form = [], False
            for follow in lines[i + 1:i + 9]:
                f = follow.strip()
                if ":" not in f:
                    break
                key, val = f.split(":", 1)
                if key.strip().lower() not in PERMISSION_FORM_FIELDS:
                    break
                saw_form = True
                if val.strip():
                    filled.append((key.strip(), " ".join(val.split())))
            if saw_form:
                if filled:
                    # what the editor needs first: who, when, how in
                    rank = {"name": 0, "appointment date": 1,
                            "appointment time": 2, "access notes": 3}
                    filled.sort(key=lambda kv: rank.get(kv[0].lower(), 9))
                    return "; ".join(f"{k}: {v}" for k, v in filled)[:160]
                continue  # empty form -- keep looking elsewhere in the cell
        if len(t) > 14:
            return t[:110]
        for follow in lines[i + 1:i + 3]:
            f = follow.strip()
            if f and len(f) > 5:
                return f[:110]
    return None


def _sort_distinctive_join(name):
    return " ".join(sorted(_sort_distinctive_tokens(name)))


def _sort_match_tier(folder_name, candidate):
    """4 exact / space-insensitive, 3 word-boundary containment,
    2 fuzzy (whole names, or the distinctive words only -- catches
    misspellings like 'Buckingam palace', 'Kew gardins', 'Camben'),
    1 shared/fuzzy distinctive token, 0 no match. Thresholds tuned
    against a battery of real misspellings AND false-positive guards
    (East end vs West End, National gallery vs National Theatre must
    never match)."""
    f, c = _sort_norm(folder_name), _sort_norm(candidate)
    if not f or not c:
        return 0
    if f == c or f.replace(" ", "") == c.replace(" ", ""):
        return 4
    if re.search(r"\b" + re.escape(f) + r"\b", c) or \
       re.search(r"\b" + re.escape(c) + r"\b", f):
        return 3
    if SequenceMatcher(None, f, c).ratio() >= 0.88 or \
       SequenceMatcher(None, f.replace(" ", ""), c.replace(" ", "")).ratio() >= 0.88:
        return 2
    dfj, dcj = _sort_distinctive_join(folder_name), _sort_distinctive_join(candidate)
    if dfj and dcj and SequenceMatcher(None, dfj, dcj).ratio() >= 0.84:
        return 2
    toks_f = _sort_distinctive_tokens(folder_name)
    toks_c = _sort_distinctive_tokens(candidate)
    if toks_f & toks_c:
        return 1
    for ft in toks_f:
        for ct in toks_c:
            if min(len(ft), len(ct)) < 6:
                continue  # 'marina' ~ 'maria' is noise, not a match
            need = 0.80 if min(len(ft), len(ct)) >= 8 else 0.86
            if SequenceMatcher(None, ft, ct).ratio() >= need:
                return 1
    return 0


def _sort_best_match(folder_name, themes, nbh_tokens=None):
    """nbh_tokens (Expedia mode): {theme_num: tokens of that
    neighbourhood's name}. A neighbourhood's name is generic when
    matching OTHER neighbourhoods' items ('Alcudia Beach' must not
    token-match 'Alcudia Medieval City Walls' on the town name) but
    stays distinctive for its own ('Port of Soller' should still match
    'Port de Soller Bay & Beach' on 'Soller')."""
    if _sort_norm(folder_name) in SORT_FOLDER_STOPLIST:
        return 0, None, None
    # 'General Valletta', 'gozo general': area footage. It may join a POI
    # only when the POI's OWN name (title or stated bin name) is inside
    # it -- 'General Rabat' -> POI 'Rabat' -- never on a shared word or
    # a shot-suggestion candidate, which would sweep a city's general
    # footage into one POI folder.
    is_general = "general" in _sort_norm(folder_name).split()
    all_nbh = set()
    if nbh_tokens:
        for toks in nbh_tokens.values():
            all_nbh |= toks
    best = (0, 0.0, None, None)
    base_extra = set(SORT_EXTRA_GENERIC)
    fn = _sort_norm(folder_name)
    try:
        for theme in themes:
            if nbh_tokens:
                own = nbh_tokens.get(theme["num"], set())
                SORT_EXTRA_GENERIC.clear()
                SORT_EXTRA_GENERIC.update(base_extra | (all_nbh - own))
            for poi in theme["pois"]:
                cand_list = poi["candidates"]
                if is_general:
                    cand_list = poi.get("strong") or poi["candidates"][:1]
                for cand in cand_list:
                    tier = _sort_match_tier(folder_name, cand)
                    if is_general and tier < 3:
                        tier = 0
                    if tier == 0:
                        continue
                    # ties on tier break by whole-name similarity, so
                    # 'Cala de Deia' prefers 'Cala Deia' over 'Deia Old
                    # Town' when both share the token 'deia'
                    ratio = SequenceMatcher(None, fn, _sort_norm(cand)).ratio()
                    if (tier, ratio) > (best[0], best[1]):
                        best = (tier, ratio, theme, poi)
    finally:
        SORT_EXTRA_GENERIC.clear()
        SORT_EXTRA_GENERIC.update(base_extra)
    return best[0], best[2], best[3]


def find_folder_by_name(folder, name):
    """Depth-first search of the bin tree for a folder by name
    (case-insensitive)."""
    if folder.GetName().strip().lower() == name.strip().lower():
        return folder
    for sub in folder.GetSubFolderList():
        found = find_folder_by_name(sub, name)
        if found:
            return found
    return None


def is_leaf_folder(folder):
    return not folder.GetSubFolderList()


def is_poi_folder(folder):
    """A POI folder is one whose subfolders are all leaves -- i.e. it
    directly holds the photographer/date bins (or nothing deeper).
    Containers like a city or region (R)/(C) folder have non-leaf
    children and are traversed through, never matched -- which is what
    stops a folder literally named 'London' being claimed by the
    'Tower of London' POI."""
    subs = folder.GetSubFolderList()
    return bool(subs) and all(is_leaf_folder(s) for s in subs)


def collect_poi_folders(container, out):
    """Depth-first: gather POI folders at any depth under a container,
    skipping already-created Theme/EXTRAS folders on reruns.

    A folder carrying an area marker -- 'Valletta_33350111 (C)',
    'Gozo Region (R)', 'Rochor (N)' -- is ALWAYS a container and is
    traversed into, never matched. The structural test alone fails when
    POI folders hold their clips directly (no photographer subfolder):
    every POI is then a leaf, so the city folder above them looks like
    a POI folder itself and the real POIs are never seen."""
    for child in container.GetSubFolderList():
        name = child.GetName()
        if name.startswith("Theme ") or name == SORT_EXTRAS_NAME:
            continue
        if CONTAINER_MARKER_RE.search(name.strip()):
            collect_poi_folders(child, out)
        elif is_poi_folder(child) or is_leaf_folder(child):
            out.append(child)
        else:
            collect_poi_folders(child, out)
    return out


def summary_dialog(title, lines):
    """Simple end-of-run report popup with an OK button."""
    dlg_disp = bmd.UIDispatcher(ui)
    dlg = dlg_disp.AddWindow(
        {
            "ID": "SummaryDlg",
            "WindowTitle": title,
            "Geometry": [240, 240, 420, 90 + 22 * len(lines)],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 6},
                [ui.Label({"Text": line, "WordWrap": True}) for line in lines]
                + [ui.Button({"ID": "BtnSummaryOk", "Text": "OK", "Weight": 0})],
            )
        ],
    )

    def on_ok(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnSummaryOk.Clicked = on_ok
    dlg.On.SummaryDlg.Close = on_ok
    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "summary dialog")
    dlg.Hide()
    release_log_widget()


def _html_escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))


def report_dialog(title, header_lines, body_lines):
    """Report popup for long output: header labels on top, then the full
    body in a scrollable, selectable TextEdit -- so the whole report can
    be copied and pasted elsewhere."""
    dlg_disp = bmd.UIDispatcher(ui)
    body_html = ("<pre style=\"font-family: Menlo, Consolas, monospace;"
                 " font-size: 12px; margin: 0;\">"
                 + _html_escape("\n".join(body_lines)) + "</pre>")
    dlg = dlg_disp.AddWindow(
        {
            "ID": "ReportDlg",
            "WindowTitle": title,
            "Geometry": [220, 140, 560, 620],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 6},
                [ui.Label({"Text": line, "WordWrap": True, "Weight": 0})
                 for line in header_lines]
                + [ui.TextEdit({"ID": "ReportText", "ReadOnly": True,
                                "Weight": 1})]
                + [ui.Label({"Text": "Select and copy freely -- the full"
                                     " report is also in the panel log.",
                             "Weight": 0}),
                   ui.Button({"ID": "BtnReportOk", "Text": "OK",
                              "Weight": 0})],
            )
        ],
    )
    ditems = dlg.GetItems()
    try:
        ditems["ReportText"].HTML = body_html
    except Exception:
        ditems["ReportText"].Text = "\n".join(body_lines)

    def on_ok(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnReportOk.Clicked = on_ok
    dlg.On.ReportDlg.Close = on_ok
    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "report dialog")
    dlg.Hide()
    release_log_widget()


def get_subfolder(parent, name):
    for sub in parent.GetSubFolderList():
        if sub.GetName() == name:
            return sub
    return None


def ensure_subfolder(media_pool, parent, name):
    existing = get_subfolder(parent, name)
    if existing:
        return existing
    return media_pool.AddSubFolder(parent, name)


def color_clips_recursive(folder, clip_color):
    """Set every clip's colour in a folder tree. Returns (ok, fail)."""
    ok = fail = 0
    for clip in folder.GetClipList():
        try:
            if clip.SetClipColor(clip_color):
                ok += 1
            else:
                fail += 1
        except Exception:
            fail += 1
    for sub in folder.GetSubFolderList():
        s_ok, s_fail = color_clips_recursive(sub, clip_color)
        ok += s_ok
        fail += s_fail
    return ok, fail


def try_set_folder_color(folder, color):
    """Bin label colours have no documented API -- attempt the plausible
    method names and report honestly. Harmless when unsupported."""
    for method_name in ("SetFolderColor", "SetClipColor", "SetColor"):
        try:
            method = getattr(folder, method_name)
            if method(color) is True:
                return True
        except Exception:
            continue
    return False


# House conventions the Clip Count walker keys on:
#   "TM - IAN 2024"  photographer/year folder -> holds clips, never a location
#   "X (N)" "X (C)" "X (HLR)"  area containers -> always recurse into them
PHOTOGRAPHER_FOLDER_RE = re.compile(r"^TM\s*[-\u2013]\s*.+\d{4}\s*$",
                                    re.IGNORECASE)
CONTAINER_MARKER_RE = re.compile(r"\((N|C|R|HLR|NEI|MC)\)\s*$", re.IGNORECASE)


def _is_photographer_folder(folder):
    return PHOTOGRAPHER_FOLDER_RE.match(folder.GetName().strip()) is not None


def collect_clip_count_rows(container, container_name, out):
    """Depth-first over the destination. A folder is a LOCATION when it
    holds nothing but photographer folders (or nothing at all); it is a
    CONTAINER when it holds any other folder or carries an area marker.
    Photographer folders sitting directly inside a container are that
    container's loose footage and get one aggregated row.
    Rows: (clip_count, label, parent_container_name)."""
    loose = len(container.GetClipList() or [])
    for child in container.GetSubFolderList():
        name = child.GetName().strip()
        if _is_photographer_folder(child):
            loose += count_clips_recursive(child)
            continue
        subs = child.GetSubFolderList()
        has_location_children = any(not _is_photographer_folder(s)
                                    for s in subs)
        if has_location_children or CONTAINER_MARKER_RE.search(name):
            collect_clip_count_rows(child, name, out)
        else:
            out.append((count_clips_recursive(child), name, container_name))
    if loose:
        out.append((loose, f"{container_name} -- loose footage", ""))
    return out


def count_clips_recursive(folder):
    """Every clip in a folder and all of its subfolders."""
    total = len(folder.GetClipList() or [])
    for sub in folder.GetSubFolderList():
        total += count_clips_recursive(sub)
    return total


MATCH_GRADES_RESET_COLOR = "Blue"   # every target clip first
MATCH_GRADES_DONE_COLOR = "Lime"    # then the ones that received a grade
MATCH_GRADES_MAX_TARGETS = 6
MATCH_GRADES_NONE = "(none)"


def _grade_source_key(timeline_item):
    """Identity of a timeline item's source clip: the Media Pool item's
    unique id where available, else its file path, else its name. Same
    source -> same key, regardless of in/out points."""
    try:
        mpi = timeline_item.GetMediaPoolItem()
    except Exception:
        return None
    if not mpi:
        return None
    return _source_key_for_mpi(mpi)


def _source_key_for_mpi(mpi):
    """The key half of _grade_source_key, for callers that already hold
    the Media Pool item."""
    try:
        uid = mpi.GetUniqueId()
        if uid:
            return ("uid", uid)
    except Exception:
        pass
    try:
        path = mpi.GetClipProperty("File Path")
        if path:
            return ("path", path)
    except Exception:
        pass
    try:
        return ("name", mpi.GetName())
    except Exception:
        return None


def _timeline_video_items(timeline):
    items = []
    try:
        track_count = timeline.GetTrackCount("video")
    except Exception:
        return items
    for track in range(1, int(track_count) + 1):
        try:
            items.extend(timeline.GetItemListInTrack("video", track) or [])
        except Exception:
            continue
    return items


def match_grades_dialog(names, n_targets, state):
    """One MAIN dropdown, n_targets target dropdowns, and a + button that
    asks for another slot. Resize() is a no-op in UIManager, so + is
    implemented by rebuilding the dialog (the caller loops).
    Returns ("run", main, targets, preview) | ("add", state) | ("cancel",)."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"action": ("cancel",)}

    target_rows = []
    for i in range(n_targets):
        target_rows.append(ui.HGroup({"Spacing": 6, "Weight": 0}, [
            ui.Label({"Text": f"Target {i + 1}", "Weight": 0.25}),
            ui.ComboBox({"ID": f"MGTarget_{i}", "Weight": 0.75}),
        ]))

    dlg = dlg_disp.AddWindow(
        {
            "ID": "MatchGradesDlg",
            "WindowTitle": "Match Grades",
            "Geometry": [220, 160, 500, 250 + 34 * n_targets],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": "MAIN timeline (grades are copied"
                                      " FROM this one)", "Weight": 0}),
                    ui.ComboBox({"ID": "MGMainCombo", "Weight": 0}),
                    ui.Label({"Text": "Target timelines (receive the"
                                      " grades)", "Weight": 0}),
                ]
                + target_rows
                + [
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.Button({"ID": "BtnMGAdd", "Text": "+",
                                   "Weight": 0.2}),
                        ui.Label({"Text": "add another target",
                                  "Weight": 0.8}),
                    ]),
                    ui.CheckBox({"ID": "MGPreview",
                                 "Text": "Preview only (report matches,"
                                         " change nothing)",
                                 "Checked": state.get("preview", True),
                                 "Weight": 0}),
                    ui.Label({"ID": "MGWarn", "Text": "", "Weight": 0}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnMGCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnMGRun", "Text": "Match Grades"}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    for name in names:
        ditems["MGMainCombo"].AddItem(name)
    if state.get("main") in names:
        ditems["MGMainCombo"].CurrentText = state["main"]
    prior = state.get("targets", [])
    for i in range(n_targets):
        combo = ditems[f"MGTarget_{i}"]
        combo.AddItem(MATCH_GRADES_NONE)
        for name in names:
            combo.AddItem(name)
        if i < len(prior) and prior[i] in names:
            combo.CurrentText = prior[i]

    def read_state():
        return {
            "main": ditems["MGMainCombo"].CurrentText,
            "targets": [ditems[f"MGTarget_{i}"].CurrentText
                        for i in range(n_targets)],
            "preview": bool(ditems["MGPreview"].Checked),
        }

    def on_run(_ev):
        s = read_state()
        main_name = s["main"]
        targets = []
        for t in s["targets"]:
            if t and t != MATCH_GRADES_NONE and t != main_name \
                    and t not in targets:
                targets.append(t)
        if not main_name:
            ditems["MGWarn"].Text = "Pick a MAIN timeline."
            return
        if not targets:
            ditems["MGWarn"].Text = ("Pick at least one target timeline"
                                     " (different from MAIN).")
            return
        result["action"] = ("run", main_name, targets, s["preview"])
        dlg_disp.ExitLoop()

    def on_add(_ev):
        if n_targets >= MATCH_GRADES_MAX_TARGETS:
            ditems["MGWarn"].Text = (f"Maximum {MATCH_GRADES_MAX_TARGETS}"
                                     f" targets.")
            return
        result["action"] = ("add", read_state())
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnMGRun.Clicked = on_run
    dlg.On.BtnMGAdd.Clicked = on_add
    dlg.On.BtnMGCancel.Clicked = on_cancel
    dlg.On.MatchGradesDlg.Close = on_cancel
    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "match grades dialog")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["action"]


def ask_match_grades(project):
    """Dialog loop: rebuild with one more target slot each time + is
    pressed. Returns (main, targets, preview) or (None, None, None)."""
    names = []
    for i in range(1, int(project.GetTimelineCount()) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            names.append(tl.GetName())
    if len(names) < 2:
        log("Match Grades needs at least two timelines in the project.")
        return None, None, None
    n_targets = 2
    state = {"preview": True}
    while True:
        action = match_grades_dialog(names, n_targets, state)
        if action[0] == "run":
            return action[1], action[2], action[3]
        if action[0] == "add":
            state = action[1]
            n_targets = min(n_targets + 1, MATCH_GRADES_MAX_TARGETS)
            continue
        return None, None, None


LIME_ART = """\
         ...-#******+=..
        .-****++=++=+==++::
      .-**++*+++:-:.=-==:=+---+.
   .=.*#**+*=*+++**==::==*+**=-++.
  .*+****+*+=--:---+-+**-++*+***+*.
    =+++#++***+*++++#**+*###*#**##%=..... ....
    +*#+**+##*###**++***#*==**#%@%-::---====--   ..
    +*****+*#%%####%@%#%%%%#**%@. .-+++===-=+==++-=..
   .++***##*####%#%@##%%##%#%@@..:====-:-==---=-+=+=-..
    :+**#**##%@@@@@@@@@%%@%#@@. -==--====-==----=--=+--..
    .++***#%@*.......*@@@@%@@+.:-+==++=====--==-===-:-=-...
     .-*##-.. .:--:..  ..%@@@-::+=-=-=---==----==-=-+=+++-.
      .=. .:*+*+=+==+*+=...@%=-:-+==-===-=:=+---====-======.
     ..:+*+-====-=---==++-..:#*:.====+--===+=--=+=-===--=-:.
    .=++-==+:--==+===+==----:-%*..:-===+==-=:=++==+===+==--.
   ..=++-========-====-==++--:-%#: -=======++====+-=======:.
 .:::-=====---=========++=+--=:-@@=. -=--==--===+========::.
 :-+++=-=-====-=====+==--=+:-++:%@@@=...----===:=====-::..:
.=-+==+===++=+-::==---====-:-++=:##@@@%=:..  .:..::....::.
.:-=++==+=-=-:*%:====+=+++--=+=*++=+##@@@@@%*==--:--===:
.:=+=+---=+===:-=++++=----:-++*+=@@#++**##%@@@@@@%*%@@@@
.::=:==+++++++++===-=+++=:-+#**-*@@@%%@@@@%%%@@@@@@@@@@#
:=:+++++==+++++=+++++=-=::+#*+*=@@@@@@@@@@@@@@%@@@@@%@@
.--:+++-=++=-=+===-=++=..+#***==@@@@@@@@%@@%%@@@@@%@%
 .:.::=+++=--=+=+==--..=##*#*=-@% @@#%@@%%%%%@@@#@
  =-....-=+=+++++=:..=#%%##*=+@@@
   @@-:... ......:=*@@@%#**%@@@%@+
   @@@@@@@*====+*%%%%##%@@%@@@@%@
    @@@@@@@@@@@@@@@@@@%@@@@@@@@@%
     %@@@@@@@@@@@@@@@@@@@@@@@%%
       @@@%%@@@@@@@@@@@@@%@%@
            @%%%%%%%%@%@@
"""


def _lime_art_html():
    """Centre the art: every line padded to the same width, then each
    line centred as its own pre-formatted paragraph -- equal widths
    mean the drawing keeps its shape while the block sits centred."""
    lines = LIME_ART.rstrip("\n").splitlines()
    width = max(len(l) for l in lines)
    style = ("white-space: pre; margin: 0; font-family: Menlo, Consolas,"
             " monospace; font-size: 7px; line-height: 7px; color: #B7E36B;")
    return "".join(f'<p align="center" style="{style}">{l.ljust(width)}</p>'
                   for l in lines)


def limes_dialog(main_name, total_lime, n_timelines, total_failed,
                 total_suspect):
    """The completion popup: the lime, a big centred headline, and the
    two lines a new teammate needs. Falls back to the plain summary
    dialog if this build's UIManager rejects any styling attribute."""
    lines = [
        f"{MATCH_GRADES_DONE_COLOR} clips already carry their grade from"
        f" '{main_name}'.  {MATCH_GRADES_RESET_COLOR} clips still need"
        f" grading.",
        f"{total_lime} clip(s) graded across {n_timelines} timeline(s).",
    ]
    if total_failed or total_suspect:
        lines.append(f"{total_failed} failed, {total_suspect} suspect --"
                     f" details in the log.")
    try:
        dlg_disp = bmd.UIDispatcher(ui)
        art_html = _lime_art_html()
        dlg = dlg_disp.AddWindow(
            {
                "ID": "LimesDlg",
                "WindowTitle": "DO NOT TOUCH THE LIMES",
                "Geometry": [240, 120, 520, 620],
                "StyleSheet": PANEL_QSS,
            },
            [
                ui.VGroup(
                    {"Spacing": 10},
                    [
                        ui.TextEdit({"ID": "LimesArt", "ReadOnly": True,
                                     "Weight": 1}),
                        ui.Label({
                            "Text": "DO NOT TOUCH THE LIMES",
                            "Alignment": {"AlignHCenter": True,
                                          "AlignVCenter": True},
                            "Font": ui.Font({"PixelSize": 30, "Bold": True}),
                            "Weight": 0,
                        }),
                    ]
                    + [ui.Label({"Text": line, "WordWrap": True,
                                 "Alignment": {"AlignHCenter": True},
                                 "Weight": 0}) for line in lines]
                    + [ui.Button({"ID": "BtnLimesOk", "Text": "OK",
                                  "Weight": 0})],
                )
            ],
        )
        ditems = dlg.GetItems()
        ditems["LimesArt"].HTML = art_html

        def on_ok(_ev):
            dlg_disp.ExitLoop()

        dlg.On.BtnLimesOk.Clicked = on_ok
        dlg.On.LimesDlg.Close = on_ok
        hold_log_widget()
        try:
            dlg.Show()
            run_loop_resilient(dlg_disp, "limes dialog")
            dlg.Hide()
        finally:
            release_log_widget()
    except Exception:
        log_quiet("Styled LIMES dialog unavailable on this build --"
                  " using plain dialog.")
        summary_dialog("DO NOT TOUCH THE LIMES",
                       ["DO NOT TOUCH THE LIMES", ""] + lines)


def on_match_grades(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return

    main_name, target_names, preview = ask_match_grades(project)
    if not main_name:
        log("Match Grades cancelled.")
        return

    timelines = {}
    for i in range(1, int(project.GetTimelineCount()) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            timelines[tl.GetName()] = tl
    main_tl = timelines.get(main_name)
    if not main_tl:
        log(f"MAIN timeline '{main_name}' not found.")
        return

    # Index MAIN: source key -> first item in timeline order
    main_index, main_counts = {}, {}
    for item in _timeline_video_items(main_tl):
        key = _grade_source_key(item)
        if key is None:
            continue
        if key not in main_index:
            main_index[key] = item
        main_counts[key] = main_counts.get(key, 0) + 1
    dupes = [main_index[k].GetName() for k, n in main_counts.items() if n > 1]

    main_items = _timeline_video_items(main_tl)
    n_no_source = sum(1 for it in main_items if _grade_source_key(it) is None)
    log(f"Match Grades -- MAIN '{main_name}': {len(main_items)} video"
        f" item(s), {len(main_index)} unique source clip(s) indexed"
        + (f", {n_no_source} item(s) with no source clip (nested"
           f" timelines, compound clips or generators)" if n_no_source else "")
        + ".")
    if not main_index:
        msg = [
            f"'{main_name}' has no clips with an identifiable source.",
            "",
            "That usually means it's built from nested timelines,"
            " compound clips or rendered exports (a review timeline)"
            " rather than the raw footage.",
            "",
            "Pick the actual cut as MAIN. Nothing was changed.",
        ]
        log("  Aborted -- MAIN has no gradable source clips; target"
            " timelines were not touched.")
        summary_dialog("Match Grades", msg)
        return
    if dupes:
        log(f"  Note: {len(dupes)} source(s) appear more than once in MAIN"
            f" -- the FIRST instance's grade is used: {', '.join(dupes)}")

    original_tl = project.GetCurrentTimeline()
    report = []
    total_lime = total_failed = total_suspect = 0
    for tname in target_names:
        target_tl = timelines.get(tname)
        if not target_tl:
            report.append(f"{tname}: NOT FOUND -- skipped")
            continue
        items = _timeline_video_items(target_tl)
        matches, unmatched = {}, 0
        for item in items:
            key = _grade_source_key(item)
            if key is None:
                continue
            if key in main_index:
                matches.setdefault(key, []).append(item)
            else:
                unmatched += 1
        n_match = sum(len(v) for v in matches.values())

        if preview:
            report.append(f"{tname}: {n_match} clip(s) would receive grades"
                          f" ({len(matches)} unique source(s));"
                          f" {unmatched} would stay {MATCH_GRADES_RESET_COLOR}")
            continue

        try:
            project.SetCurrentTimeline(target_tl)
        except Exception:
            pass

        # Step 1: every clip in the target back to the reset colour, so
        # no stale Lime from an earlier run can lie.
        for item in items:
            try:
                item.SetClipColor(MATCH_GRADES_RESET_COLOR)
            except Exception:
                pass

        # Step 2: copy grades (a failed batch retries clip by clip, so
        # one bad clip can't sink its siblings); Step 3: Lime EVERY clip
        # CopyGrades reported success on. The node-count check is
        # advisory only -- it logs names, it never withholds the Lime.
        lime = failed = suspect = 0
        suspect_names = []
        for key, targets in matches.items():
            src_item = main_index[key]
            try:
                ok = src_item.CopyGrades(targets)
            except Exception:
                ok = False
            copied = list(targets) if ok else []
            if not ok:
                for t in targets:
                    try:
                        if src_item.CopyGrades([t]):
                            copied.append(t)
                        else:
                            failed += 1
                    except Exception:
                        failed += 1
            try:
                src_nodes = src_item.GetNodeGraph().GetNumNodes()
            except Exception:
                src_nodes = 0
            for t in copied:
                try:
                    t.SetClipColor(MATCH_GRADES_DONE_COLOR)
                except Exception:
                    pass
                lime += 1
                if src_nodes:
                    try:
                        dst_nodes = t.GetNodeGraph().GetNumNodes()
                        if dst_nodes and dst_nodes < src_nodes:
                            suspect += 1
                            suspect_names.append(t.GetName())
                    except Exception:
                        pass
        if suspect_names:
            log(f"  {tname}: {len(suspect_names)} clip(s) report fewer"
                f" nodes than their MAIN source (marked Lime anyway --"
                f" worth an eyeball): {', '.join(suspect_names[:12])}"
                + (" ..." if len(suspect_names) > 12 else ""))
        total_lime += lime
        total_failed += failed
        total_suspect += suspect
        line = (f"{tname}: {lime} clip(s) graded and marked"
                f" {MATCH_GRADES_DONE_COLOR}")
        if failed:
            line += f", {failed} FAILED (left {MATCH_GRADES_RESET_COLOR})"
        if suspect:
            line += f", {suspect} flagged suspect in the log"

        line += f"; {unmatched} untouched clip(s) set to {MATCH_GRADES_RESET_COLOR}"
        report.append(line)
        log("  " + line)

    if original_tl:
        try:
            project.SetCurrentTimeline(original_tl)
        except Exception:
            pass

    if preview:
        body = list(report)
        if dupes:
            body += ["", "Sources appearing more than once in MAIN"
                         " (first instance's grade used):"]
            body += [f"  {d}" for d in dupes]
        body += ["", "PREVIEW ONLY -- nothing was changed."]
        report_dialog("Match Grades -- Preview",
                      [f"MAIN timeline: {main_name}",
                       f"Unique sources in MAIN: {len(main_index)}"], body)
        return

    limes_dialog(main_name, total_lime, len(target_names),
                 total_failed, total_suspect)


# ---------------------------------------------------------------------------
# Colour Cross Check -- tick a set of timelines, find every shot (same
# source clip, whatever its in/out points) that is graded differently
# between them, pick the version you like, and copy it to every other use.
#
# "Graded differently" is decided per use, from three things that can all
# be read WITHOUT switching timelines, so the scan never moves the playhead:
#   colour  the clip grade exported as a 17-point LUT. Catches every
#           colour-domain change, down to a nudged wheel or a qualifier.
#   tools   which tools each node uses. Catches the spatial work a LUT
#           can't hold (windows, NR, blur...). Empty nodes are ignored,
#           and window POSITIONS and TRACKING aren't compared -- a reframed
#           shot often needs its windows moved, and CopyGrades doesn't carry
#           tracking across (it's tied to the clip's own frames), so it
#           would flag the same shot after every apply.
#   group   the clip's colour group, whose pre/post-clip grades are part of
#           the look. Optional, for timelines meant to sit in different
#           client groups.
# ExportLUT only works while the Color page is open (tested on 20.2.1: False
# on Edit, True on Color, for clips on any timeline), so the scan opens it.
# Only previews, Show in Resolve and Apply move the playhead, and the
# timeline, page and playhead you started on are put back at the end.
#
# Long work (scan, apply, previews) runs one small step per event: setting
# a hidden field's text queues a TextChanged, and the dialog's own loop
# delivers it -- so windows repaint and Cancel is heard between steps.
# (ui.Timer ticks never arrive on this build; see the lower-thirds job.)
# ---------------------------------------------------------------------------
XCHECK_LUT_TOLERANCE = 0.0005     # per LUT value; half a 10-bit code value
XCHECK_CARD_SLOTS = 4             # variants shown side by side
XCHECK_USES_LISTED = 6            # per card, before "...and N more"
XCHECK_THUMB_MIN_W = 160          # previews grow with the window from here
XCHECK_PICKER_GEOMETRY = (80, 60, 1240, 780)
XCHECK_NAME_CHARS = 34            # longer timeline names are middle-elided
XCHECK_SETTLE_SECONDS = 0.35      # let Resolve land on a frame before a grab
XCHECK_VERSION_PREFIX = "Cross Check"
# Node tools that are per-clip analysis, not part of the look.
XCHECK_IGNORED_TOOL_WORDS = ("Tracking", "Stabiliz")
# Resolve keeps no time for a grade change (nor does a Cloud project's
# database live on this Mac), so Cross Check keeps its own history: every
# scan fingerprints each use, and a changed fingerprint means the grade
# changed between that scan and the previous one.
XCHECK_HISTORY_PATH = os.path.expanduser(
    "~/Library/Application Support/Infinite Forms/cross_check_history.json")
XCHECK_HISTORY_KEEP_DAYS = 120
# Source types that carry no grade worth comparing.
XCHECK_NOT_GRADED_TYPES = ("title", "generator", "matte")
# Source types that don't hide the shot underneath them, so a preview can
# be taken through them: titles, adjustment clips, and stills -- on an
# upper track a still is a graphic (the full-length logo bug, location
# pills), and treating it as opaque left whole timelines unpreviewable.
XCHECK_OVERLAY_TYPES = ("title", "adjustment", "still")
# Remembered between runs: ticked timelines per project, and the options.
XCHECK_STATE = {"ticked": {}, "groups": True, "previews": True,
                "keep_versions": True}


def _xcheck_clip_type(mpi):
    try:
        return (mpi.GetClipProperty("Type") or "").lower()
    except Exception:
        return ""


def _xcheck_read_lut(path):
    """The numbers in an exported .cube, in file order. The header (title,
    size) is skipped -- only the table itself is the grade."""
    values = []
    try:
        with open(path, "r") as handle:
            for line in handle:
                line = line.strip()
                if line and (line[0].isdigit() or line[0] in "-."):
                    values.extend(float(v) for v in line.split())
    except Exception:
        return None
    return values or None


def _xcheck_node_tools(item):
    """(node count, tool signature). The signature is the sorted set of
    tools in each node; nodes with no tools in them don't change the
    picture, so they're left out. None if the node graph can't be read."""
    try:
        graph = item.GetNodeGraph()
        count = int(graph.GetNumNodes() or 0)
    except Exception:
        return 0, None
    signature = []
    for index in range(1, count + 1):
        try:
            tools = graph.GetToolsInNode(index) or []
        except Exception:
            tools = []
        if isinstance(tools, dict):
            tools = list(tools.values())
        tools = [str(t) for t in tools
                 if not any(w in str(t) for w in XCHECK_IGNORED_TOOL_WORDS)]
        if tools:
            signature.append(tuple(sorted(tools)))
    return count, tuple(sorted(signature))


def _xcheck_color_page():
    """Open the Color page if it isn't already -- ExportLUT refuses
    anywhere else. Doesn't move the playhead or change timeline. Returns
    True if it had to switch."""
    try:
        if (resolve.GetCurrentPage() or "") == "color":
            return False
        resolve.OpenPage("color")
    except Exception:
        return False
    time.sleep(0.3)
    return True


def _xcheck_export_lut(item, lut_path):
    """The clip's grade as LUT numbers, or None. Retries once on the Color
    page, because the person can switch pages while a long scan runs."""
    for attempt in (0, 1):
        try:
            os.remove(lut_path)     # a failed export must not read a stale file
        except OSError:
            pass
        try:
            if item.ExportLUT(getattr(resolve, "EXPORT_LUT_17PTCUBE", 1), lut_path):
                return _xcheck_read_lut(lut_path)
        except Exception:
            pass
        if attempt == 0 and not _xcheck_color_page():
            return None
    return None


def _xcheck_fingerprint(item, lut_path):
    """Everything the comparison looks at, for one timeline item."""
    fp = {"lut": _xcheck_export_lut(item, lut_path), "nodes": 0,
          "tools": None, "group": ""}
    fp["nodes"], fp["tools"] = _xcheck_node_tools(item)
    try:
        group = item.GetColorGroup()
        fp["group"] = group.GetName() if group else ""
    except Exception:
        pass
    return fp


def _xcheck_differences(a, b, use_groups):
    """Why two fingerprints count as different grades -- [] means same."""
    reasons = []
    lut_a, lut_b = a["lut"], b["lut"]
    if (lut_a is None) != (lut_b is None):
        reasons.append("colour")
    elif lut_a is not None and lut_a != lut_b:
        if len(lut_a) != len(lut_b) or any(
                abs(x - y) > XCHECK_LUT_TOLERANCE for x, y in zip(lut_a, lut_b)):
            reasons.append("colour")
    if a["tools"] != b["tools"]:
        reasons.append("node tools")
    if use_groups and a["group"] != b["group"]:
        reasons.append("colour group")
    return reasons


def _xcheck_is_ungraded(fp):
    return fp["tools"] == ()


# --- Grade history (when did a grade last change?) --------------------------
XCHECK_VERSION_RE = re.compile(r"^Cross Check (\d{4}-\d{2}-\d{2} \d{2}:\d{2})")


def _xcheck_fp_hash(fp):
    """Stable digest of a fingerprint, for the history file. Exports are
    bit-identical for an unchanged grade, so any difference is a change."""
    lut = fp["lut"]
    colour = "none" if lut is None else ",".join(f"{v:.4f}" for v in lut)
    return hashlib.sha1(f"{colour}|{fp['tools']!r}|{fp['group']}"
                        .encode("utf-8")).hexdigest()


def _xcheck_history_load(project_key):
    """(whole file, this project's {use key: entry}). Never raises -- a
    missing or damaged file just means no history yet."""
    try:
        with open(XCHECK_HISTORY_PATH, "r") as handle:
            data = json.load(handle)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    project = data.get(str(project_key))
    if not isinstance(project, dict):
        project = data[str(project_key)] = {}
    return data, project


def _xcheck_history_save(data):
    """Write the history atomically, dropping uses not seen for months."""
    cutoff = time.time() - XCHECK_HISTORY_KEEP_DAYS * 86400
    for project in data.values():
        if isinstance(project, dict):
            for key in [k for k, e in project.items()
                        if not isinstance(e, dict)
                        or e.get("last_seen", 0) < cutoff]:
                del project[key]
    try:
        os.makedirs(os.path.dirname(XCHECK_HISTORY_PATH), exist_ok=True)
        partial = XCHECK_HISTORY_PATH + ".tmp"
        with open(partial, "w") as handle:
            json.dump(data, handle)
        os.replace(partial, XCHECK_HISTORY_PATH)
    except Exception:
        log_quiet("Colour Cross Check: couldn't save the grade history.")


def _xcheck_use_key(use, ctx):
    """One use's identity across sessions: its timeline's and its own
    unique ids."""
    if "key" not in use:
        try:
            ids = ctx.setdefault("tl_ids", {})
            if use["tl_name"] not in ids:
                ids[use["tl_name"]] = use["tl"].GetUniqueId()
            use["key"] = f"{ids[use['tl_name']]}|{use['item'].GetUniqueId()}"
        except Exception:
            use["key"] = None
    return use["key"]


def _xcheck_version_time(item):
    """When Cross Check put this clip's current grade there, read from the
    "Cross Check YYYY-MM-DD HH:MM" version it created -- or None."""
    try:
        name = (item.GetCurrentVersion() or {}).get("versionName") or ""
        match = XCHECK_VERSION_RE.match(name)
        if match:
            return time.mktime(time.strptime(match.group(1), "%Y-%m-%d %H:%M"))
    except Exception:
        pass
    return None


def _xcheck_note_grade(ctx, use, fp, applied=False):
    """Record this use's grade in the history and set use["change"] to the
    latest known change, (earliest, latest, "applied"|"seen"), or None."""
    now = time.time()
    history = ctx.get("history")
    key = _xcheck_use_key(use, ctx)
    digest = _xcheck_fp_hash(fp)
    entry = None
    if history is not None and key:
        entry = history.get(key)
        if not isinstance(entry, dict):
            entry = history[key] = {"hash": digest, "first_seen": now,
                                    "last_seen": now, "changed": None}
        elif applied:
            entry.update(hash=digest, last_seen=now, changed=[now, now])
        elif entry.get("hash") != digest:
            # Changed some time after the last scan that saw the old grade.
            entry.update(hash=digest, changed=[entry.get("last_seen", now), now],
                         last_seen=now)
        else:
            entry["last_seen"] = now
    known = []
    if applied:
        known.append((now, now, "applied"))
    else:
        stamped = _xcheck_version_time(use["item"])
        if stamped:
            known.append((stamped, stamped, "applied"))
    if entry and entry.get("changed"):
        low, high = entry["changed"]
        known.append((low, high, "applied" if low == high else "seen"))
    use["change"] = max(known, key=lambda c: c[1]) if known else None
    use["first_seen"] = entry.get("first_seen") if entry else None


def _xcheck_when(stamp, since=None):
    """'9 Oct 13:05' -- or just '13:05' when `since` is the same day."""
    moment = time.localtime(stamp)
    if since is not None and time.localtime(since)[:3] == moment[:3]:
        return time.strftime("%H:%M", moment)
    text = f"{moment.tm_mday} {time.strftime('%b %H:%M', moment)}"
    if moment.tm_year != time.localtime().tm_year:
        text = f"{moment.tm_mday} {time.strftime('%b %Y %H:%M', moment)}"
    return text


def _xcheck_last_change(variant, ctx):
    """(time to rank by or None, card line) for the most recent known grade
    change across a variant's uses."""
    best = None
    for use in variant["uses"]:
        change = use.get("change")
        if change and (best is None or change[1] > best[1]):
            best = change
    if best:
        low, high, how = best
        if how == "applied":
            return high, f"Grade applied by Cross Check {_xcheck_when(high)}"
        return high, (f"Grade changed between {_xcheck_when(low)}"
                      f" and {_xcheck_when(high, low)}")
    firsts = [u["first_seen"] for u in variant["uses"] if u.get("first_seen")]
    if not firsts:
        return None, "No grade history"
    if min(firsts) >= ctx.get("scan_started", 0) - 1:
        return None, "First check -- changes show from next run"
    return None, f"No change seen since {_xcheck_when(min(firsts))}"


def _xcheck_tc_to_frames(tc, base, drop):
    parts = re.split(r"[:;.,]", (tc or "").strip())
    if len(parts) != 4:
        return None
    try:
        h, m, s, f = (int(p) for p in parts)
    except ValueError:
        return None
    frames = ((h * 60 + m) * 60 + s) * base + f
    if drop:
        minutes = h * 60 + m
        frames -= (base // 15) * (minutes - minutes // 10)
    return frames


def _xcheck_frames_to_tc(frames, base, drop):
    frames = max(0, int(frames))
    if drop:
        dropped = base // 15                  # 2 at 29.97, 4 at 59.94
        per_ten = base * 600 - dropped * 9
        per_min = base * 60 - dropped
        tens, rem = divmod(frames, per_ten)
        frames += dropped * 9 * tens
        if rem > dropped:
            frames += dropped * ((rem - dropped) // per_min)
    sep = ";" if drop else ":"
    return (f"{frames // (base * 3600):02d}:{frames // (base * 60) % 60:02d}:"
            f"{frames // base % 60:02d}{sep}{frames % base:02d}")


def _xcheck_tc_format(timeline):
    """(frames per timecode second, drop-frame?) for a timeline."""
    try:
        rate = float(str(timeline.GetSetting("timelineFrameRate")).split()[0])
    except Exception:
        rate = 24.0
    base = int(round(rate)) or 24
    drop = False
    if base % 30 == 0:
        try:
            drop = str(timeline.GetSetting("timelineDropFrameTimecode")) == "1"
        except Exception:
            pass
        try:
            drop = drop or ";" in (timeline.GetStartTimecode() or "")
        except Exception:
            pass
    return base, drop


def _xcheck_timeline_info(use, ctx):
    """Per-timeline facts the picker needs, read once: timecode format,
    aspect ratio, and when the timeline was created."""
    info = ctx["tl_info"].get(use["tl_name"])
    if info:
        return info
    timeline = use["tl"]
    base, drop = _xcheck_tc_format(timeline)
    try:
        width = float(timeline.GetSetting("timelineResolutionWidth"))
        height = float(timeline.GetSetting("timelineResolutionHeight"))
    except Exception:
        width, height = 16.0, 9.0
    if width <= 0 or height <= 0:
        width, height = 16.0, 9.0
    info = {"base": base, "drop": drop, "aspect": width / height}
    ctx["tl_info"][use["tl_name"]] = info
    return info


def _xcheck_elide(name, limit=XCHECK_NAME_CHARS):
    """Shorten from the middle, keeping the end -- where version numbers
    and dates live in a timeline name."""
    if len(name) <= limit:
        return name
    head = (limit - 1) // 2
    return name[:head] + "…" + name[len(name) - (limit - 1 - head):]


def _xcheck_use_label(use, ctx):
    info = _xcheck_timeline_info(use, ctx)
    where = f"{use['tl_name']} · V{use['track']}"
    if use.get("start") is not None:
        where += " · " + _xcheck_frames_to_tc(use["start"], info["base"],
                                                   info["drop"])
    return where


def _xcheck_use_lines(use, ctx):
    """Two short lines for a card: the (shortened) timeline name, then
    track, timecode and anything that stops it showing in the edit."""
    info = _xcheck_timeline_info(use, ctx)
    detail = f" V{use['track']}"
    if use.get("start") is not None:
        detail += " · " + _xcheck_frames_to_tc(use["start"], info["base"],
                                                    info["drop"])
    if use.get("clip_on") is False:
        detail += " · clip disabled"
    elif use.get("track_on") is False:
        detail += " · track off"
    return [_xcheck_elide(use["tl_name"]), detail]


def _xcheck_timelines(project):
    """[(name, timeline)] in project order."""
    out = []
    for i in range(1, int(project.GetTimelineCount() or 0) + 1):
        timeline = project.GetTimelineByIndex(i)
        if timeline:
            out.append((timeline.GetName(), timeline))
    return out


def xcheck_scan(timelines, use_groups, ctx):
    """Index every video item of the given timelines by source clip, then
    fingerprint every use of each shot that appears in more than one of
    them and split the uses into grade variants. Read-only throughout.

    A generator for xcheck_progress: yields (done, total, detail) between
    small steps and returns (conflicts, stats). Every grade it reads is
    recorded in the grade history -- saved even if the scan is stopped,
    since those are real observations."""
    ctx["history_data"], ctx["history"] = _xcheck_history_load(
        ctx.get("project_key"))
    try:
        result = yield from _xcheck_scan_steps(timelines, use_groups, ctx)
    finally:
        _xcheck_history_save(ctx["history_data"])
    return result


def _xcheck_scan_steps(timelines, use_groups, ctx):
    started = ctx["scan_started"] = time.time()
    _xcheck_color_page()
    uses_by_source, order, gradable, types = {}, [], {}, {}
    n_items = 0
    track_counts = []
    for _tl_name, timeline in timelines:
        try:
            track_counts.append(int(timeline.GetTrackCount("video") or 0))
        except Exception:
            track_counts.append(0)
    total_tracks, tracks_done = sum(track_counts), 0
    for (tl_name, timeline), track_count in zip(timelines, track_counts):
        layers = ctx["layers"].setdefault(tl_name, {})
        for track in range(1, track_count + 1):
            yield (tracks_done, total_tracks,
                   f"Step 1 of 2 -- reading {tl_name}, V{track}")
            tracks_done += 1
            try:
                track_items = timeline.GetItemListInTrack("video", track) or []
            except Exception:
                continue
            opaque = layers.setdefault(track, [])
            for item in track_items:
                n_items += 1
                try:
                    mpi = item.GetMediaPoolItem()
                except Exception:
                    mpi = None
                if not mpi:
                    continue        # effects-library titles and generators
                key = _source_key_for_mpi(mpi)
                if key is None:
                    continue
                if key not in types:
                    types[key] = _xcheck_clip_type(mpi)
                    gradable[key] = not any(word in types[key]
                                            for word in XCHECK_NOT_GRADED_TYPES)
                if not any(word in types[key] for word in XCHECK_OVERLAY_TYPES):
                    opaque.append(item)
                if not gradable[key]:
                    continue
                if key not in uses_by_source:
                    uses_by_source[key] = []
                    order.append(key)
                uses_by_source[key].append({"tl_name": tl_name, "tl": timeline,
                                            "track": track, "item": item})
        print(f"[Colour Cross Check] indexed '{tl_name}'")

    shared = [key for key in order
              if len({u["tl_name"] for u in uses_by_source[key]}) > 1]
    n_uses = sum(len(uses_by_source[key]) for key in shared)
    log(f"  {n_items} clip(s) indexed in {time.time() - started:.0f}s;"
        f" {len(shared)} shot(s) appear in more than one timeline --"
        f" comparing {n_uses} use(s)...")

    conflicts, unreadable, done = [], 0, 0
    for key in shared:
        variants = []
        try:
            shot_name = uses_by_source[key][0]["item"].GetName()
        except Exception:
            shot_name = "clip"
        for use in uses_by_source[key]:
            yield (done, n_uses,
                   f"Step 2 of 2 -- comparing grades: {shot_name} in"
                   f" {use['tl_name']}")
            fp = _xcheck_fingerprint(use["item"], ctx["lut_path"])
            use["group"] = fp["group"]
            _xcheck_note_grade(ctx, use, fp)
            if fp["lut"] is None:
                unreadable += 1
            for variant in variants:
                if not _xcheck_differences(variant["fp"], fp, use_groups):
                    variant["uses"].append(use)
                    break
            else:
                variants.append({"fp": fp, "uses": [use]})
            done += 1
        if len(variants) > 1:
            conflicts.append(_xcheck_build_conflict(variants, use_groups))

    stats = {"items": n_items, "shared": len(shared), "uses": n_uses,
             "unreadable": unreadable, "seconds": time.time() - started}
    return conflicts, stats


def _xcheck_build_conflict(variants, use_groups):
    """Order a shot's variants (graded before ungraded, most-used first),
    letter them, note why each differs from A, and read the positions the
    picker shows -- only for shots that actually conflict."""
    variants.sort(key=lambda v: (_xcheck_is_ungraded(v["fp"]), -len(v["uses"])))
    for index, variant in enumerate(variants):
        variant["letter"] = chr(65 + index) if index < 26 else f"#{index + 1}"
        variant["preview"] = None
        variant["show_next"] = 0
        variant["reasons"] = (_xcheck_differences(variants[0]["fp"], variant["fp"],
                                                  use_groups) if index else [])
        for use in variant["uses"]:
            for field, getter in (("start", "GetStart"), ("end", "GetEnd"),
                                  ("src_start", "GetSourceStartFrame"),
                                  ("src_end", "GetSourceEndFrame")):
                try:
                    use[field] = int(getattr(use["item"], getter)())
                except Exception:
                    use[field] = None
            # Whether the clip and its track are enabled is NOT read here:
            # Resolve reports every track of a timeline that isn't open as
            # disabled. It's read once the timeline is opened for a preview
            # (see _xcheck_check_visible); None means not known yet.
            use["clip_on"] = use["track_on"] = None
    seen, split = {}, []
    for index, variant in enumerate(variants):
        for use in variant["uses"]:
            first = seen.setdefault(use["tl_name"], index)
            if first != index and use["tl_name"] not in split:
                split.append(use["tl_name"])
    try:
        name = variants[0]["uses"][0]["item"].GetName()
    except Exception:
        name = "(unnamed clip)"
    return {"name": name, "variants": variants, "split": split}


# --- Moving Resolve to a shot (previews, Show in Resolve) ------------------
# Resolve only reports clip/track enable state truthfully for the timeline
# that is OPEN: ask about any other timeline and every track comes back
# disabled (tested on 20.2.1 -- all six tracks "off" until the timeline was
# opened, all "on" while open, all "off" again after leaving). So anything
# that reads enable state runs after _xcheck_open_timeline.
def _xcheck_open_timeline(project, use, ctx):
    """Color page + this use's timeline. True once it's the open one."""
    ctx["moved"] = True
    _xcheck_color_page()
    try:
        current = project.GetCurrentTimeline()
        if current and current.GetUniqueId() == use["tl"].GetUniqueId():
            return True
        if not project.SetCurrentTimeline(use["tl"]):
            return False
    except Exception:
        return False
    time.sleep(XCHECK_SETTLE_SECONDS)     # let the switch land before reading
    # Anything cached about this timeline may predate the person toggling
    # tracks -- read it fresh now that it's open.
    for key in [k for k in ctx["spans"] if k[0] == use["tl_name"]]:
        del ctx["spans"][key]
    return True


def _xcheck_check_visible(use):
    """Is this use's clip enabled and its track on? Only meaningful while
    its timeline is open. The answer is kept on the use for its card."""
    try:
        use["clip_on"] = bool(use["item"].GetClipEnabled())
    except Exception:
        use["clip_on"] = True
    try:
        use["track_on"] = bool(use["tl"].GetIsTrackEnabled("video",
                                                           use["track"]))
    except Exception:
        use["track_on"] = True
    return use["clip_on"] and use["track_on"]


def _xcheck_cover_spans(use, ctx):
    """[(start, end)] of everything opaque, enabled and on an enabled
    track above this use -- what would hide it in the viewer. Only valid
    while the use's timeline is open."""
    timeline = use["tl"]
    spans = []
    for track, opaque in ctx["layers"].get(use["tl_name"], {}).items():
        if track <= use["track"]:
            continue
        cache_key = (use["tl_name"], track)
        if cache_key not in ctx["spans"]:
            track_spans = []
            try:
                enabled = timeline.GetIsTrackEnabled("video", track)
            except Exception:
                enabled = True
            if enabled:
                for item in opaque:
                    try:
                        if item.GetClipEnabled():
                            track_spans.append((int(item.GetStart()),
                                                int(item.GetEnd())))
                    except Exception:
                        pass
            ctx["spans"][cache_key] = track_spans
        spans.extend(ctx["spans"][cache_key])
    return spans


def _xcheck_clear_frame(use, ctx):
    """(frame, covered): a frame inside this use where nothing opaque sits
    on a higher track, so a preview shows THIS shot. covered=True means
    every frame tried is hidden and the middle frame is returned anyway."""
    start, end = use.get("start"), use.get("end")
    if start is None or end is None or end <= start:
        return None, True
    spans = _xcheck_cover_spans(use, ctx)
    length = end - start
    for fraction in (0.5, 0.3, 0.7, 0.15, 0.85):
        frame = start + int(length * fraction)
        if not any(s <= frame < e for s, e in spans):
            return frame, False
    return start + length // 2, True


def _xcheck_known_hidden(use):
    """True only when a check (with its timeline open) found it hidden."""
    return use.get("clip_on") is False or use.get("track_on") is False


def _xcheck_preview_source(conflict):
    """The source frame to preview every variant at, so the cards show the
    same moment with different grades rather than different moments. It's
    the frame inside a use of the most variants (ideally all)."""
    if "preview_src" in conflict:
        return conflict["preview_src"]
    ranges = [(index, use["src_start"], use["src_end"])
              for index, variant in enumerate(conflict["variants"])
              for use in variant["uses"]
              if use.get("src_start") is not None
              and use.get("src_end") is not None
              and not _xcheck_known_hidden(use)]
    candidates = {(a + b) // 2 for _, a, b in ranges}
    for i, (vi, a1, b1) in enumerate(ranges):
        for vj, a2, b2 in ranges[i + 1:]:
            low, high = max(a1, a2), min(b1, b2)
            if vi != vj and low <= high:
                candidates.add((low + high) // 2)
    best = None
    if candidates:
        best = max(sorted(candidates), key=lambda s: len(
            {vi for vi, a, b in ranges if a <= s <= b}))
    conflict["preview_src"] = best
    return best


def _xcheck_frame_for_source(use, source_frame):
    """Timeline frame showing `source_frame` of this use, or None if the
    use doesn't contain it. Scales for speed changes."""
    s0, s1 = use.get("src_start"), use.get("src_end")
    t0, t1 = use.get("start"), use.get("end")
    if None in (s0, s1, t0, t1, source_frame) or not s0 <= source_frame <= s1:
        return None
    span = max(1, s1 - s0)
    frame = t0 + int(round((source_frame - s0) * max(0, t1 - 1 - t0) / span))
    return max(t0, min(frame, t1 - 1))


def _xcheck_park(project, use, ctx, frame=None):
    """Bring Resolve to one use of a shot: Color page, its timeline, the
    playhead on it. Returns True if the playhead was placed."""
    if not _xcheck_open_timeline(project, use, ctx):
        return False
    if frame is None:
        frame, _covered = _xcheck_clear_frame(use, ctx)
        if frame is None:
            return False
    info = _xcheck_timeline_info(use, ctx)
    try:
        return bool(use["tl"].SetCurrentTimecode(
            _xcheck_frames_to_tc(frame, info["base"], info["drop"])))
    except Exception:
        return False


def _xcheck_write_png(path, width, height, rgb):
    """Minimal 8-bit RGB PNG writer -- no imaging library in Resolve's
    Python to lean on."""
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride]
                   for y in range(height))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    with open(path, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                                  8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw))
                     + chunk(b"IEND", b""))


def _xcheck_thumbnail_png(use, path):
    """Fallback preview: the Color page's thumbnail of its current clip.
    Only trusted when that current clip IS this use -- otherwise it would
    be a picture of something else."""
    timeline = use["tl"]
    try:
        current = timeline.GetCurrentVideoItem()
        if not current or current.GetUniqueId() != use["item"].GetUniqueId():
            return False
        thumb = timeline.GetCurrentClipThumbnailImage() or {}
        width, height = int(thumb["width"]), int(thumb["height"])
        rgb = base64.b64decode(thumb["data"])
    except Exception:
        return False
    if width <= 0 or height <= 0 or len(rgb) < width * height * 3:
        return False
    try:
        _xcheck_write_png(path, width, height, rgb)
    except Exception:
        return False
    return True


def _xcheck_grab_preview(project, conflict, variant, ctx):
    """Export the frame Resolve shows for one use of this variant as its
    preview. Only uses that are visible in their edit qualify -- grabbing a
    disabled clip's frame captured the clip underneath it (a different
    shot) -- and that is only knowable with the timeline open, so each use
    is opened before it's judged. Prefers the conflict's shared source
    frame so all cards show the same moment. A variant that can't be
    previewed is marked "" with what stopped it in preview_why: a list of
    (what, timeline) pairs."""
    if variant.get("preview") is not None:
        return
    variant["preview"] = ""
    reasons = []
    source_frame = _xcheck_preview_source(conflict)
    # Not-known-hidden uses first, then those containing the shared frame.
    uses = sorted(variant["uses"], key=lambda u: (
        _xcheck_known_hidden(u),
        _xcheck_frame_for_source(u, source_frame) is None))
    for use in uses[:3]:
        where = _xcheck_elide(use["tl_name"])
        if not _xcheck_open_timeline(project, use, ctx):
            reasons.append(("couldn't open", where))
            continue
        if not _xcheck_check_visible(use):
            reasons.append(("clip is disabled" if use["clip_on"] is False
                            else f"V{use['track']} is switched off", where))
            continue
        frame = _xcheck_frame_for_source(use, source_frame)
        same = frame is not None and not any(
            s <= frame < e for s, e in _xcheck_cover_spans(use, ctx))
        if not same:
            frame, covered = _xcheck_clear_frame(use, ctx)
            if frame is None or covered:
                reasons.append(("hidden under a clip above", where))
                continue
        if not _xcheck_park(project, use, ctx, frame):
            reasons.append(("couldn't move the playhead", where))
            continue
        time.sleep(XCHECK_SETTLE_SECONDS)
        ctx["seq"] += 1
        # Unique names: Qt caches images by path, and a reused path would
        # show the previous shot.
        stem = os.path.join(ctx["tmp"], f"preview_{ctx['seq']}")
        for ext in (".jpg", ".png"):
            try:
                ok = project.ExportCurrentFrameAsStill(stem + ext)
            except Exception:
                ok = False
            if ok and os.path.isfile(stem + ext):
                variant["preview"] = stem + ext
                break
        else:
            if _xcheck_thumbnail_png(use, stem + "_thumb.png"):
                variant["preview"] = stem + "_thumb.png"
        if variant["preview"]:
            variant["preview_aspect"] = _xcheck_timeline_info(use, ctx)["aspect"]
            variant["preview_same"] = same
            return
        reasons.append(("Resolve wouldn't export a frame", where))
    variant["preview_why"] = reasons


def _xcheck_snapshot(project):
    snap = {"timeline": None, "tc": "", "page": ""}
    try:
        snap["page"] = resolve.GetCurrentPage() or ""
    except Exception:
        pass
    try:
        snap["timeline"] = project.GetCurrentTimeline()
        if snap["timeline"]:
            snap["tc"] = snap["timeline"].GetCurrentTimecode() or ""
    except Exception:
        pass
    return snap


def _xcheck_restore(project, snap, moved):
    """Back to the page the run started from, and -- if anything moved
    the playhead -- the timeline and playhead too."""
    if moved and snap["timeline"]:
        try:
            project.SetCurrentTimeline(snap["timeline"])
            if snap["tc"]:
                snap["timeline"].SetCurrentTimecode(snap["tc"])
        except Exception:
            pass
    try:
        if snap["page"] and (resolve.GetCurrentPage() or "") != snap["page"]:
            resolve.OpenPage(snap["page"])
    except Exception:
        pass


# --- Dialogs ----------------------------------------------------------------
XCHECK_BAR_CELLS = 32


def _xcheck_bar_html(done, total):
    fraction = (done / total) if total else 0.0
    filled = int(round(fraction * XCHECK_BAR_CELLS))
    return ('<span style="font-family: Menlo, Consolas, monospace;'
            ' font-size: 14px;"><span style="color:#C4A253;">'
            + "█" * filled + '</span><span style="color:#2B3E30;">'
            + "█" * (XCHECK_BAR_CELLS - filled)
            + f'</span></span>&nbsp;&nbsp;<b>{int(fraction * 100)}%</b>')


def xcheck_progress(title, steps):
    """Run a generator (see xcheck_scan) in a small window with a progress
    bar and Cancel. One step per event, pumped through a hidden field, so
    the bar moves and Cancel works mid-run. Returns (outcome, result) with
    outcome "done", "cancelled" or "error" (result = the traceback)."""
    dlg_disp = bmd.UIDispatcher(ui)
    state = {"outcome": None, "result": None, "ticks": 0, "cancel": False}
    dlg = dlg_disp.AddWindow(
        {
            "ID": "XCProgressDlg",
            "WindowTitle": "Colour Cross Check",
            "Geometry": [260, 220, 560, 170],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": f'<span style="font-size:15px;"><b>'
                                      f'{_html_escape(title)}</b></span>',
                              "Weight": 0}),
                    ui.Label({"ID": "XGBar", "Text": _xcheck_bar_html(0, 0),
                              "Weight": 0}),
                    ui.Label({"ID": "XGDetail", "Text": "Starting...",
                              "Weight": 0}),
                    ui.LineEdit({"ID": "XGPump", "Text": "", "Weight": 0}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Label({"Text": "", "Weight": 1}),
                        ui.Button({"ID": "BtnXGCancel", "Text": "Cancel",
                                   "Weight": 0}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    try:
        ditems["XGPump"].Hidden = True
    except Exception:
        pass

    def finish(outcome, result=None):
        state["outcome"], state["result"] = outcome, result
        dlg_disp.ExitLoop()

    def tick(_ev=None):
        if state["outcome"]:
            return
        if state["cancel"]:
            steps.close()
            finish("cancelled")
            return
        try:
            done, total, detail = next(steps)
        except StopIteration as stop:
            finish("done", stop.value)
            return
        except Exception:
            finish("error", traceback.format_exc())
            return
        ditems["XGBar"].Text = _xcheck_bar_html(done, total)
        ditems["XGDetail"].Text = (f'<span style="color:#8A9384;">'
                                   f'{_html_escape(detail)}</span>')
        state["ticks"] += 1
        ditems["XGPump"].Text = str(state["ticks"])     # queues the next step

    def on_cancel(_ev=None):
        state["cancel"] = True
        ditems["XGDetail"].Text = "Stopping after this step..."

    def _noop(_ev=None):
        pass
    for event_name in ("TextEdited", "EditingFinished", "ReturnPressed"):
        try:
            setattr(dlg.On.XGPump, event_name, _noop)
        except Exception:
            pass
    dlg.On.XGPump.TextChanged = tick
    dlg.On.BtnXGCancel.Clicked = on_cancel
    dlg.On.XCProgressDlg.Close = on_cancel
    hold_log_widget()
    try:
        dlg.Show()
        ditems["XGPump"].Text = "start"
        run_loop_resilient(dlg_disp, "cross check progress")
        dlg.Hide()
    finally:
        release_log_widget()
    if state["outcome"] is None:
        # The loop gave up (dispatcher error storm) before the work ended.
        steps.close()
        return "cancelled", None
    return state["outcome"], state["result"]


def xcheck_select_dialog(names, ticked, use_groups):
    """Tick the timelines to compare. Click a row to tick/untick it; the
    filter narrows the list and 'Tick all shown' ticks what's left (type
    "V3", tick all shown, done). Returns (ticked names in project order,
    use_groups) or None."""
    dlg_disp = bmd.UIDispatcher(ui)
    ticked = set(name for name in ticked if name in names)
    result = {"value": None}

    dlg = dlg_disp.AddWindow(
        {
            "ID": "XCSelectDlg",
            "WindowTitle": "Colour Cross Check",
            "Geometry": [200, 120, 640, 680],
            "StyleSheet": PANEL_QSS,
        },
        [
            # Labels here use explicit <br> line breaks, not WordWrap: a
            # wrapped label in a layout gets one line's height and the rest
            # is clipped (reported as an unreadable header).
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": '<span style="font-size:15px;"><b>'
                                      'Tick the timelines to compare.</b>'
                                      '</span><br>Every shot used in more than'
                                      ' one of them is checked for a different'
                                      ' grade --<br>in/out points don\'t'
                                      ' matter. Click a row to tick or untick'
                                      ' it.',
                              "Weight": 0}),
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.LineEdit({"ID": "XCFilter", "Weight": 1,
                                     "PlaceholderText": "Filter, e.g. V3 HCOM"}),
                        ui.Button({"ID": "BtnXCTickShown",
                                   "Text": "Tick all shown", "Weight": 0}),
                        ui.Button({"ID": "BtnXCClear", "Text": "Clear",
                                   "Weight": 0}),
                    ]),
                    ui.Tree({"ID": "XCTree", "Weight": 1,
                             "SortingEnabled": False,
                             "AlternatingRowColors": True,
                             "Events": {"ItemClicked": True}}),
                    ui.Label({"ID": "XCCount", "Text": "", "Weight": 0}),
                    ui.CheckBox({"ID": "XCGroups",
                                 "Text": "A different colour group counts as"
                                         " a different grade",
                                 "Checked": use_groups, "Weight": 0}),
                    ui.Label({"Text": '<span style="color:#8A9384;">Untick'
                                      ' when the timelines are meant to sit in'
                                      ' different client groups<br>(Expedia vs'
                                      ' Skyscanner): only clip grades are then'
                                      ' compared and copied, and<br>groups are'
                                      ' left alone.</span>',
                              "Weight": 0}),
                    ui.Label({"ID": "XCWarn", "Text": "", "Weight": 0}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnXCCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnXCRun", "Text": "Run Cross Check"}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    tree = ditems["XCTree"]
    try:
        tree.ColumnCount = 2
        header = tree.NewItem()
        header.Text[0] = "✓"
        header.Text[1] = "Timeline"
        tree.SetHeaderItem(header)
        tree.ColumnWidth[0] = 34
    except Exception:
        pass

    def shown():
        tokens = (ditems["XCFilter"].Text or "").lower().split()
        return [n for n in names if all(t in n.lower() for t in tokens)]

    def update_count():
        hidden = len([n for n in ticked if n not in shown()])
        ditems["XCCount"].Text = (f"{len(ticked)} timeline(s) ticked"
                                  + (f" ({hidden} hidden by the filter)"
                                     if hidden else ""))

    def refresh(_ev=None):
        try:
            tree.Clear()
        except Exception:
            pass
        for name in shown():
            row = tree.NewItem()
            row.Text[0] = "✓" if name in ticked else ""
            row.Text[1] = name
            tree.AddTopLevelItem(row)
        update_count()

    def on_click(ev=None):
        row = None
        try:
            row = ev["item"]
        except Exception:
            pass
        if row is None:
            try:
                row = tree.CurrentItem()
            except Exception:
                row = None
        if row is None:
            return
        name = row.Text[1]
        if not name:
            return
        if name in ticked:
            ticked.discard(name)
            row.Text[0] = ""
        else:
            ticked.add(name)
            row.Text[0] = "✓"
        ditems["XCWarn"].Text = ""
        update_count()

    def on_tick_shown(_ev=None):
        ticked.update(shown())
        refresh()

    def on_clear(_ev=None):
        ticked.clear()
        refresh()

    def on_run(_ev=None):
        picked = [n for n in names if n in ticked]
        if len(picked) < 2:
            ditems["XCWarn"].Text = "Tick at least two timelines."
            return
        result["value"] = (picked, bool(ditems["XCGroups"].Checked))
        dlg_disp.ExitLoop()

    def on_cancel(_ev=None):
        dlg_disp.ExitLoop()

    def _noop(_ev=None):
        pass
    for widget, events in (("XCTree", ("ItemChanged", "ItemSelectionChanged",
                                       "CurrentItemChanged")),
                           ("XCFilter", ("TextEdited", "EditingFinished",
                                         "ReturnPressed")),
                           ("XCGroups", ("Toggled",))):
        for event_name in events:
            try:
                setattr(getattr(dlg.On, widget), event_name, _noop)
            except Exception:
                pass

    dlg.On.XCTree.ItemClicked = guard(on_click)
    dlg.On.XCFilter.TextChanged = guard(refresh)
    dlg.On.BtnXCTickShown.Clicked = guard(on_tick_shown)
    dlg.On.BtnXCClear.Clicked = guard(on_clear)
    dlg.On.BtnXCRun.Clicked = guard(on_run)
    dlg.On.BtnXCCancel.Clicked = on_cancel
    dlg.On.XCSelectDlg.Close = on_cancel
    refresh()
    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "cross check timeline picker")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["value"]


def _xcheck_tool_summary(signature, width=None):
    """The distinct tools in a grade, mixers left out. With a width, a list
    of lines broken between tool names, never inside one."""
    seen = []
    for node in signature or ():
        for tool in node:
            if "Mixer" not in tool and tool not in seen:
                seen.append(tool)
    if len(seen) > 6:
        seen = seen[:6] + [f"+{len(seen) - 6} more"]
    if width is None:
        return ", ".join(seen)
    lines = []
    for tool in seen:
        if lines and len(lines[-1]) + len(tool) + 2 <= width:
            lines[-1] += ", " + tool
        else:
            lines.append(tool)
    return lines


def _xcheck_variant_html(variant, chosen, latest, use_groups, ctx):
    """(card HTML, line count). Every line is short and broken by hand --
    a word-wrapped label in a layout clips its last lines on resize, which
    is how a third timeline went missing from a card."""
    fp = variant["fp"]
    grey = '<span style="color:#8A9384;">{}</span>'
    warn = '<span style="color:#E8A06A;">{}</span>'
    head = (f'<span style="font-size:18px; color:#C4A253;">'
            f'<b>{variant["letter"]}</b></span>')
    if chosen:
        head += ' &nbsp;<span style="color:#B7E36B;"><b>✓ CHOSEN</b></span>'
    if latest:
        head += (' &nbsp;<span style="color:#7FC8E8;"><b>LATEST'
                 ' CHANGE</b></span>')
    lines = [head]
    if _xcheck_is_ungraded(fp):
        lines.append(warn.format("<b>UNGRADED</b>") + " -- nothing in its nodes")
    if fp["lut"] is None:
        lines.append(warn.format("Colour unreadable"))
    lines.append(f"Nodes: {fp['nodes'] if fp['tools'] is not None else '?'}")
    if use_groups:
        lines.append("Group: " + _html_escape(fp["group"] or "none"))
    else:
        groups = sorted({u.get("group") or "none" for u in variant["uses"]})
        lines.append("Group: " + _html_escape(", ".join(groups)))
    for chunk in _xcheck_tool_summary(fp["tools"], width=40):
        lines.append(grey.format(_html_escape(chunk)))
    if variant["reasons"]:
        lines.append(warn.format("Differs from A: "
                                 + ", ".join(variant["reasons"])))
    stamp, change_text = _xcheck_last_change(variant, ctx)
    lines.append((('<span style="color:#7FC8E8;">{}</span>' if stamp is not None
                   else grey).format(_html_escape(change_text))))
    lines.append(f"<b>Used {len(variant['uses'])}x:</b>")
    for use in variant["uses"][:XCHECK_USES_LISTED]:
        name, detail = _xcheck_use_lines(use, ctx)
        lines.append(_html_escape(name))
        lines.append(grey.format(_html_escape(detail)))
    extra = len(variant["uses"]) - XCHECK_USES_LISTED
    if extra > 0:
        lines.append(f"...and {extra} more")
    return "<br>".join(lines), len(lines)


def _xcheck_thumb_html(variant, width, same_frame_note):
    path = variant.get("preview")
    if path:
        height = int(width / (variant.get("preview_aspect") or 16 / 9.0))
        html = f'<img src="{path}" width="{width}" height="{height}">'
        if same_frame_note:
            html += ('<br><span style="color:#E8A06A;">Different moment from'
                     ' the other previews</span>')
        return html
    if path == "":
        lines = ["<b>No preview</b>"]
        for what, where in (variant.get("preview_why") or [])[:2]:
            lines += [_html_escape(what), " in " + _html_escape(where)]
        lines += ["Fix it and press Grab previews,", "or use Show in Resolve."]
        return '<span style="color:#8A9384;">' + "<br>".join(lines) + "</span>"
    return '<span style="color:#8A9384;">No preview yet</span>'


def xcheck_picker(project, conflicts, ctx):
    """Step through the conflicts one shot at a time: a card per variant
    with a preview, where it's used, Show in Resolve (cycles through its
    uses in Resolve's own viewer) and Use. Choosing advances to the next
    shot. Returns True to go to the review screen, False if cancelled.
    Choices, position and previews live on ctx and the conflicts, so
    coming back from the review screen picks up exactly where it was."""
    dlg_disp = bmd.UIDispatcher(ui)
    choices = ctx["choices"]
    geometry = list(XCHECK_PICKER_GEOMETRY)
    state = {"offset": 0, "apply": False, "ticks": 0, "fit_ticks": 0,
             "closed": False, "thumb_w": XCHECK_THUMB_MIN_W * 2}

    # The preview label takes all the spare height (Weight 1) and the
    # picture is then fitted INSIDE it (see on_fit). Sizing the picture from
    # the window instead cropped it: the label didn't grow to match, so a
    # wide picture showed as a strip through its middle.
    cards = []
    for slot in range(XCHECK_CARD_SLOTS):
        cards.append(ui.VGroup({"ID": f"XPCard_{slot}", "Spacing": 4}, [
            ui.Label({"ID": f"XPThumb_{slot}", "Text": "", "Weight": 1,
                      "MinimumSize": [XCHECK_THUMB_MIN_W, 96],
                      "Alignment": {"AlignHCenter": True,
                                    "AlignBottom": True}}),
            ui.Label({"ID": f"XPInfo_{slot}", "Text": "", "Weight": 0,
                      "Alignment": {"AlignLeft": True, "AlignTop": True}}),
            ui.HGroup({"Spacing": 4, "Weight": 0}, [
                ui.Button({"ID": f"BtnXPShow_{slot}", "Text": "Show in Resolve"}),
                ui.Button({"ID": f"BtnXPUse_{slot}", "Text": "Use"}),
            ]),
        ]))

    dlg = dlg_disp.AddWindow(
        {
            "ID": "XCPickerDlg",
            "WindowTitle": "Colour Cross Check",
            "Geometry": geometry,
            # Below this the four cards no longer fit and the right-hand
            # edge (tally, buttons) gets clipped.
            "MinimumSize": [980, 620],
            "StyleSheet": PANEL_QSS,
            # Resize drives the preview size; Close must stay listed once
            # Events is given.
            "Events": {"Close": True, "Resize": True},
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.Label({"ID": "XPHeader", "Text": "", "Weight": 1}),
                        ui.Label({"ID": "XPTally", "Text": "", "Weight": 0}),
                    ]),
                    ui.Label({"Text": '<span style="color:#8A9384;">LATEST'
                                      ' CHANGE marks the most recently changed'
                                      ' grade. Resolve doesn\'t timestamp grades,'
                                      ' so Cross Check notices changes between'
                                      ' its own runs<br>and knows when it'
                                      ' applied a grade itself -- the more often'
                                      ' it runs during a job, the more it'
                                      ' knows.</span>',
                              "Weight": 0}),
                    # No WordWrap on these (see the timeline picker): the
                    # note carries its own <br>, and status gets a full row.
                    ui.Label({"ID": "XPNote", "Text": "", "Weight": 0}),
                    ui.HGroup({"Spacing": 14, "Weight": 1}, cards),
                    ui.Label({"ID": "XPStatus", "Text": "", "Weight": 0}),
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.Button({"ID": "BtnXPMore", "Text": "More variants",
                                   "Weight": 0}),
                        ui.Label({"Text": "", "Weight": 1}),
                        ui.CheckBox({"ID": "XPAuto", "Text": "Auto previews",
                                     "Checked": XCHECK_STATE["previews"],
                                     "Weight": 0}),
                        ui.Button({"ID": "BtnXPGrab", "Text": "Grab previews",
                                   "Weight": 0}),
                    ]),
                    ui.LineEdit({"ID": "XPPump", "Text": "", "Weight": 0}),
                    ui.LineEdit({"ID": "XPFitPump", "Text": "", "Weight": 0}),
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.Button({"ID": "BtnXPPrev", "Text": "< Previous shot",
                                   "Weight": 0}),
                        ui.Button({"ID": "BtnXPSkip", "Text": "Skip shot",
                                   "Weight": 0}),
                        ui.Button({"ID": "BtnXPNext", "Text": "Next shot >",
                                   "Weight": 0}),
                        ui.Label({"Text": "", "Weight": 1}),
                        ui.Button({"ID": "BtnXPCancel", "Text": "Cancel",
                                   "Weight": 0}),
                        # Not "&": Qt eats it as a shortcut marker.
                        ui.Button({"ID": "BtnXPApply", "Text": "Review and Apply",
                                   "Weight": 0}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    try:
        ditems["XPPump"].Hidden = True
        ditems["XPFitPump"].Hidden = True
    except Exception:
        pass

    def status(text):
        ditems["XPStatus"].Text = text

    def current():
        return conflicts[ctx["index"]]

    def render():
        conflict = current()
        variants = conflict["variants"]
        chosen = choices.get(ctx["index"])
        offset = state["offset"]
        n_timelines = len({u["tl_name"] for v in variants for u in v["uses"]})
        n_uses = sum(len(v["uses"]) for v in variants)
        ditems["XPHeader"].Text = (
            f'<span style="font-size:15px;"><b>{_html_escape(conflict["name"])}'
            f'</b></span> &nbsp;<span style="color:#8A9384;">graded'
            f' {len(variants)} ways across {n_timelines} timeline(s),'
            f' {n_uses} use(s)</span>')
        ditems["XPTally"].Text = (f"Shot {ctx['index'] + 1} of {len(conflicts)}"
                                  f"  ·  {len(choices)} decided")
        ditems["XPNote"].Text = (
            '<span style="color:#E8A06A;"><b>Graded differently WITHIN '
            + _html_escape(", ".join(_xcheck_elide(n) for n in conflict["split"]))
            + "</b><br>The source is used more than once there. Applying"
            " makes those uses match too -- skip the shot if that's"
            " deliberate.</span>"
            if conflict["split"] else "")

        # LATEST CHANGE goes on one variant only, and only when its last
        # known change is strictly the most recent.
        stamps = [_xcheck_last_change(v, ctx)[0] for v in variants]
        known = [s for s in stamps if s is not None]
        latest = (max(known) if known and stamps.count(max(known)) == 1
                  else None)
        shown = list(range(offset, min(offset + XCHECK_CARD_SLOTS,
                                       len(variants))))
        infos = {i: _xcheck_variant_html(variants[i], i == chosen,
                                         stamps[i] is not None
                                         and stamps[i] == latest,
                                         ctx["use_groups"], ctx)
                 for i in shown}
        # Same number of text lines in every card, so the previews above
        # them line up -- they sit at the bottom of their space, which
        # ended at a different height for each card.
        tallest = max(n for _, n in infos.values())
        infos = {i: (html + "<br>&nbsp;" * (tallest - n), tallest)
                 for i, (html, n) in infos.items()}
        for slot in range(XCHECK_CARD_SLOTS):
            index = offset + slot
            try:
                ditems[f"XPCard_{slot}"].Hidden = index >= len(variants)
            except Exception:
                pass
            if index >= len(variants):
                continue
            variant = variants[index]
            ditems[f"XPInfo_{slot}"].Text = infos[index][0]
            try:
                ditems[f"XPInfo_{slot}"].ToolTip = "\n".join(
                    _xcheck_use_label(u, ctx) for u in variant["uses"])
            except Exception:
                pass
            ditems[f"BtnXPUse_{slot}"].Text = (
                f"✓ Using {variant['letter']}" if index == chosen
                else f"Use {variant['letter']}")
        more = len(variants) > XCHECK_CARD_SLOTS
        try:
            ditems["BtnXPMore"].Hidden = not more
        except Exception:
            pass
        if more:
            last = min(offset + XCHECK_CARD_SLOTS, len(variants))
            ditems["BtnXPMore"].Text = (f"Variants {offset + 1}-{last}"
                                        f" of {len(variants)} >")
        set_thumbs()
        # Cards appear and disappear between shots; without a fresh layout
        # a hidden card kept its column (or a returning one got none) until
        # the window was next resized.
        try:
            dlg.RecalcLayout()
        except Exception:
            pass
        kick_fit()          # the card count may have changed their width

    def caption_shown(variant):
        """'Different moment' note under a preview -- only worth saying
        when some other card IS at the shared frame."""
        others = any(v.get("preview_same") for v in current()["variants"])
        return bool(others and variant.get("preview")
                    and not variant.get("preview_same"))

    def set_thumbs():
        for slot, variant in enumerate(visible_variants()):
            ditems[f"XPThumb_{slot}"].Text = _xcheck_thumb_html(
                variant, state["thumb_w"], caption_shown(variant))

    def kick_fit():
        state["fit_ticks"] += 1
        ditems["XPFitPump"].Text = str(state["fit_ticks"])   # queues on_fit

    def on_fit(_ev=None):
        """Fit the whole frame inside the space the layout gave the first
        preview label, keeping its aspect ratio. Runs a tick after any
        render or resize, once the layout has settled."""
        if state["closed"]:
            return
        try:
            geo = ditems["XPThumb_0"].Geometry
            values = [geo[k] for k in sorted(geo)] if isinstance(geo, dict) \
                else list(geo)
            box_w, box_h = int(values[2]), int(values[3])
        except Exception:
            return
        visible = visible_variants()
        aspect = next((v.get("preview_aspect") for v in visible
                       if v.get("preview_aspect")), 16 / 9.0)
        if any(caption_shown(v) for v in visible):
            box_h -= 22
        width = int(max(XCHECK_THUMB_MIN_W,
                        min(box_w - 4, (box_h - 4) * aspect)))
        if abs(width - state["thumb_w"]) > 3:
            state["thumb_w"] = width
            set_thumbs()

    def on_resize(_ev=None):
        kick_fit()

    def visible_variants():
        variants = current()["variants"]
        return variants[state["offset"]:state["offset"] + XCHECK_CARD_SLOTS]

    def kick():
        state["ticks"] += 1
        ditems["XPPump"].Text = str(state["ticks"])     # queues on_pump

    def grab(_ev=None):
        """Previews arrive one per pump tick, so the window repaints and
        buttons stay live between grabs."""
        if any(v.get("preview") is None for v in visible_variants()):
            kick()

    def on_grab_button(_ev=None):
        """The button also retries cards that failed -- after a track has
        been switched on or a clip enabled, say. Auto previews don't, so
        moving between shots never loops on a dead card."""
        for variant in visible_variants():
            if variant.get("preview") == "":
                variant["preview"] = None
        current().pop("preview_src", None)
        render()
        grab()

    def on_pump(_ev=None):
        if state["closed"]:
            return
        visible = visible_variants()
        pending = [v for v in visible if v.get("preview") is None]
        if not pending:
            return
        status(f"Grabbing previews -- {len(pending)} to go. Resolve jumps"
               f" between timelines while this runs.")
        _xcheck_grab_preview(project, current(), pending[0], ctx)
        render()
        if len(pending) > 1:
            kick()
            return
        missing = sum(1 for v in visible if not v.get("preview"))
        status(f"{missing} variant(s) without a preview -- Show in Resolve"
               f" works for every variant." if missing else "")

    def go(index):
        ctx["index"] = max(0, min(index, len(conflicts) - 1))
        state["offset"] = 0
        status("")
        render()
        if ditems["XPAuto"].Checked:
            grab()

    def make_use(slot):
        def on_use(_ev=None):
            index = state["offset"] + slot
            variants = current()["variants"]
            if index >= len(variants):
                return
            choices[ctx["index"]] = index
            if ctx["index"] < len(conflicts) - 1:
                go(ctx["index"] + 1)
                status(f"Previous shot: using {variants[index]['letter']}.")
            else:
                render()
                status("That was the last shot -- Review & Apply when ready.")
        on_use.__name__ = f"xcheck_use_{slot}"
        return on_use

    def make_show(slot):
        def on_show(_ev=None):
            index = state["offset"] + slot
            variants = current()["variants"]
            if index >= len(variants):
                return
            variant = variants[index]
            uses = variant["uses"]
            n = variant["show_next"] % len(uses)
            variant["show_next"] += 1
            use = uses[n]
            if _xcheck_park(project, use, ctx):
                # The timeline is open now, so its enable state is real.
                visible = _xcheck_check_visible(use)
                render()
                status(f"Showing {variant['letter']} ({n + 1} of {len(uses)}):"
                       f" {_xcheck_use_label(use, ctx)}"
                       + ("" if visible else
                          " -- DISABLED here, so the viewer shows what's"
                          " underneath")
                       + (" -- click again for the next use"
                          if len(uses) > 1 else ""))
            else:
                status("Couldn't move Resolve to that clip.")
        on_show.__name__ = f"xcheck_show_{slot}"
        return on_show

    def on_more(_ev=None):
        variants = current()["variants"]
        state["offset"] += XCHECK_CARD_SLOTS
        if state["offset"] >= len(variants):
            state["offset"] = 0
        render()
        if ditems["XPAuto"].Checked:
            grab()

    def on_skip(_ev=None):
        choices.pop(ctx["index"], None)
        if ctx["index"] < len(conflicts) - 1:
            go(ctx["index"] + 1)
        else:
            render()

    def on_apply(_ev=None):
        if not choices:
            status("Nothing chosen yet -- pick a variant with Use first.")
            return
        state["apply"] = state["closed"] = True
        dlg_disp.ExitLoop()

    def on_cancel(_ev=None):
        state["closed"] = True
        dlg_disp.ExitLoop()

    def _noop(_ev=None):
        pass
    for widget, events in (("XPAuto", ("Toggled",)),
                           ("XPPump", ("TextEdited", "EditingFinished",
                                       "ReturnPressed")),
                           ("XPFitPump", ("TextEdited", "EditingFinished",
                                          "ReturnPressed"))):
        for event_name in events:
            try:
                setattr(getattr(dlg.On, widget), event_name, _noop)
            except Exception:
                pass
    dlg.On.XPPump.TextChanged = guard(on_pump)
    dlg.On.XPFitPump.TextChanged = guard(on_fit)
    dlg.On.XCPickerDlg.Resize = guard(on_resize)

    for slot in range(XCHECK_CARD_SLOTS):
        getattr(dlg.On, f"BtnXPUse_{slot}").Clicked = guard(make_use(slot))
        getattr(dlg.On, f"BtnXPShow_{slot}").Clicked = guard(make_show(slot))
    dlg.On.BtnXPMore.Clicked = guard(on_more)
    dlg.On.BtnXPGrab.Clicked = guard(on_grab_button)
    dlg.On.BtnXPPrev.Clicked = guard(lambda _ev=None: go(ctx["index"] - 1))
    dlg.On.BtnXPNext.Clicked = guard(lambda _ev=None: go(ctx["index"] + 1))
    dlg.On.BtnXPSkip.Clicked = guard(on_skip)
    dlg.On.BtnXPApply.Clicked = guard(on_apply)
    dlg.On.BtnXPCancel.Clicked = on_cancel
    dlg.On.XCPickerDlg.Close = on_cancel

    hold_log_widget()
    try:
        render()
        dlg.Show()
        if XCHECK_STATE["previews"]:
            grab()          # fills the cards in live, once the loop runs
        run_loop_resilient(dlg_disp, "cross check picker")
        XCHECK_STATE["previews"] = bool(ditems["XPAuto"].Checked)
        dlg.Hide()
    finally:
        release_log_widget()
    return state["apply"]


def _xcheck_targets(conflict, chosen_index):
    """Every use that isn't already in the chosen variant."""
    return [use for index, variant in enumerate(conflict["variants"])
            if index != chosen_index for use in variant["uses"]]


def xcheck_review_dialog(conflicts, choices):
    """Last look before anything changes. Returns ("apply", keep_versions),
    ("back",) or ("cancel",)."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"action": ("cancel",)}
    lines, all_timelines, n_clips = [], set(), 0
    for ci in sorted(choices):
        conflict = conflicts[ci]
        chosen = conflict["variants"][choices[ci]]
        targets = _xcheck_targets(conflict, choices[ci])
        timelines = sorted({u["tl_name"] for u in targets})
        all_timelines.update(timelines)
        n_clips += len(targets)
        lines.append(f"{conflict['name']}: use {chosen['letter']}"
                     f" -> {len(targets)} clip(s) in {', '.join(timelines)}")
    skipped = len(conflicts) - len(choices)
    if skipped:
        lines += ["", f"{skipped} shot(s) skipped -- left exactly as they are."]
    body_html = ("<pre style=\"font-family: Menlo, Consolas, monospace;"
                 " font-size: 12px; margin: 0;\">"
                 + _html_escape("\n".join(lines)) + "</pre>")

    dlg = dlg_disp.AddWindow(
        {
            "ID": "XCReviewDlg",
            "WindowTitle": "Colour Cross Check -- Review",
            "Geometry": [220, 140, 680, 580],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": f'<span style="font-size:15px;"><b>'
                                      f'{len(choices)} shot(s) chosen.</b>'
                                      f'</span><br>{n_clips} clip(s) across'
                                      f" {len(all_timelines)} timeline(s) will"
                                      f" take the chosen grade.",
                              "Weight": 0}),
                    ui.TextEdit({"ID": "XCReviewText", "ReadOnly": True,
                                 "Weight": 1}),
                    ui.CheckBox({"ID": "XCKeepVersions",
                                 "Text": "Keep each clip's old grade as a"
                                         " local version",
                                 "Checked": XCHECK_STATE["keep_versions"],
                                 "Weight": 0}),
                    ui.Label({"Text": '<span style="color:#8A9384;">The new'
                                      ' grade goes into a new local version'
                                      f' named "{XCHECK_VERSION_PREFIX} ...";'
                                      '<br>the old one stays on the clip'
                                      ' (Color page &gt; right-click the clip'
                                      ' &gt; Local Versions to switch back).'
                                      '<br>A clip whose version can\'t be made'
                                      ' is left untouched.</span>',
                              "Weight": 0}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnXCBack", "Text": "< Back to shots"}),
                        ui.Button({"ID": "BtnXCRevCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnXCApply", "Text": "Apply"}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    try:
        ditems["XCReviewText"].HTML = body_html
    except Exception:
        ditems["XCReviewText"].Text = "\n".join(lines)

    def on_apply(_ev=None):
        keep = bool(ditems["XCKeepVersions"].Checked)
        XCHECK_STATE["keep_versions"] = keep
        result["action"] = ("apply", keep)
        dlg_disp.ExitLoop()

    def on_back(_ev=None):
        result["action"] = ("back",)
        dlg_disp.ExitLoop()

    def on_cancel(_ev=None):
        dlg_disp.ExitLoop()

    def _noop(_ev=None):
        pass
    for widget, event_name in (("XCKeepVersions", "Toggled"),
                               ("XCReviewText", "TextChanged")):
        try:
            setattr(getattr(dlg.On, widget), event_name, _noop)
        except Exception:
            pass
    dlg.On.BtnXCApply.Clicked = on_apply
    dlg.On.BtnXCBack.Clicked = on_back
    dlg.On.BtnXCRevCancel.Clicked = on_cancel
    dlg.On.XCReviewDlg.Close = on_cancel
    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "cross check review")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["action"]


# --- Apply ------------------------------------------------------------------
def _xcheck_new_version(use, base_name):
    """Give the target a fresh local version and make it current, so the
    copy lands there and the old grade survives in the version it was in.
    Records how to undo it on the use. False = no safe version, so the
    clip must not be touched."""
    item = use["item"]
    try:
        current = item.GetCurrentVersion() or {}
        previous = current.get("versionName")
        vtype = int(current.get("versionType") or 0)
        existing = item.GetVersionNameList(vtype) or []
        if isinstance(existing, dict):
            existing = list(existing.values())
    except Exception:
        return False
    if not previous:
        return False
    name, n = base_name, 2
    while name in existing:
        name, n = f"{base_name} ({n})", n + 1
    try:
        if not item.AddVersion(name, vtype):
            return False
        if not item.LoadVersionByName(name, vtype):
            item.DeleteVersionByName(name, vtype)
            return False
    except Exception:
        return False
    use["backup"] = (previous, name, vtype)
    return True


def _xcheck_undo_version(use):
    previous, name, vtype = use.pop("backup", (None, None, 0))
    if not previous:
        return
    try:
        use["item"].LoadVersionByName(previous, vtype)
        use["item"].DeleteVersionByName(name, vtype)
    except Exception:
        pass


def _xcheck_copy(src_item, use):
    """CopyGrades onto one target -- one clip per call, so a bad clip
    can't sink the rest and each step of the progress bar is one clip."""
    try:
        return bool(src_item.CopyGrades([use["item"]]))
    except Exception:
        return False


def _xcheck_match_group(item, group):
    """Put the target in the chosen clip's colour group (or out of any
    group, if the chosen clip has none)."""
    try:
        current = item.GetColorGroup()
        if group is None:
            return current is None or bool(item.RemoveFromColorGroup())
        if current is not None and current.GetName() == group.GetName():
            return True
        return bool(item.AssignToColorGroup(group))
    except Exception:
        return False


def _xcheck_apply_one(src_item, src_fp, src_group, use, ctx, keep_versions,
                      version_name):
    """Copy the chosen grade onto one target and check it landed. Returns
    (outcome, problem): outcome is a key of the run's totals, problem a
    line for the report or None."""
    label = _xcheck_use_label(use, ctx)
    if keep_versions and not _xcheck_new_version(use, version_name):
        return "untouched", "no backup version, left untouched: " + label
    if not _xcheck_copy(src_item, use):
        _xcheck_undo_version(use)
        return "failed", "copy FAILED, left as it was: " + label
    if ctx["use_groups"]:
        _xcheck_match_group(use["item"], src_group)
    # Re-read the target: the report says what landed, not what was tried.
    landed = _xcheck_fingerprint(use["item"], ctx["lut_path"])
    _xcheck_note_grade(ctx, use, landed, applied=True)
    reasons = _xcheck_differences(src_fp, landed, ctx["use_groups"])
    if reasons:
        return "differs", (f"copied, but {', '.join(reasons)} still differ"
                           f" -- worth an eyeball: {label}")
    return "matched", None


def xcheck_apply(project, conflicts, choices, ctx, keep_versions, report):
    """Copy each chosen grade onto every other use of its shot.

    A generator for xcheck_progress, one target clip per step. Results go
    into `report` as they happen ("totals", "body"), so a run stopped
    part-way still reports exactly what changed. Each change is stamped in
    the grade history."""
    try:
        result = yield from _xcheck_apply_steps(project, conflicts, choices,
                                                ctx, keep_versions, report)
    finally:
        if "history_data" in ctx:
            _xcheck_history_save(ctx["history_data"])
    return result


def _xcheck_apply_steps(project, conflicts, choices, ctx, keep_versions,
                        report):
    version_name = f"{XCHECK_VERSION_PREFIX} {time.strftime('%Y-%m-%d %H:%M')}"
    totals = report.setdefault("totals", {"matched": 0, "differs": 0,
                                          "failed": 0, "untouched": 0})
    body = report.setdefault("body", [])
    jobs = [(ci, sorted(_xcheck_targets(conflicts[ci], choices[ci]),
                        key=lambda u: u["tl_name"]))
            for ci in sorted(choices)]
    total, done = sum(len(targets) for _, targets in jobs), 0
    _xcheck_color_page()
    current_tl = None
    for ci, targets in jobs:
        conflict = conflicts[ci]
        chosen = conflict["variants"][choices[ci]]
        src_item = chosen["uses"][0]["item"]
        # Compare against the chosen clip as it is NOW -- it may have been
        # touched in Resolve since the scan.
        src_fp = _xcheck_fingerprint(src_item, ctx["lut_path"])
        src_group = None
        if ctx["use_groups"]:
            try:
                src_group = src_item.GetColorGroup()
            except Exception:
                src_group = None
        matched = 0
        report["current"] = (conflict["name"], 0, len(targets))
        for use in targets:
            yield done, total, (f"{conflict['name']} ({chosen['letter']})"
                                f" -> {use['tl_name']}")
            done += 1
            if use["tl_name"] != current_tl:
                try:
                    project.SetCurrentTimeline(use["tl"])
                except Exception:
                    pass
                ctx["moved"] = True
                current_tl = use["tl_name"]
            outcome, problem = _xcheck_apply_one(src_item, src_fp, src_group,
                                                 use, ctx, keep_versions,
                                                 version_name)
            totals[outcome] += 1
            matched += outcome == "matched"
            report["current"] = (conflict["name"], matched, len(targets))
            if problem:
                log(f"    {conflict['name']}: {problem}")
                body.append(f"    {problem}")
        line = (f"{conflict['name']}: {chosen['letter']} -> {matched} of"
                f" {len(targets)} clip(s) now match")
        log("  " + line)
        body.append(line)
        report["current"] = None
    return report


# --- Panel button -----------------------------------------------------------
def on_colour_cross_check(ev):
    project, _, _ = get_context()
    if not project:
        log("No project open.")
        return
    timelines = _xcheck_timelines(project)
    if len(timelines) < 2:
        log("Colour Cross Check needs at least two timelines in the project.")
        return
    names = [name for name, _ in timelines]
    try:
        project_key = project.GetUniqueId() or project.GetName()
    except Exception:
        project_key = None
    remembered = XCHECK_STATE["ticked"].get(project_key)
    if remembered is None:
        current = project.GetCurrentTimeline()
        remembered = [current.GetName()] if current else []

    picked = xcheck_select_dialog(names, remembered, XCHECK_STATE["groups"])
    if not picked:
        log("Colour Cross Check cancelled.")
        return
    ticked, use_groups = picked
    XCHECK_STATE["ticked"][project_key] = ticked
    XCHECK_STATE["groups"] = use_groups
    selected = [(name, tl) for name, tl in timelines if name in set(ticked)]

    tmp = tempfile.mkdtemp(prefix="infinite_forms_xcheck_")
    ctx = {"tmp": tmp, "lut_path": os.path.join(tmp, "grade.cube"),
           "use_groups": use_groups, "layers": {}, "spans": {},
           "tl_info": {}, "seq": 0, "moved": False, "choices": {},
           "index": 0, "project_key": project_key}
    snapshot = _xcheck_snapshot(project)
    try:
        log(f"Colour Cross Check -- comparing {len(selected)} timeline(s)...")
        outcome, result = xcheck_progress(
            f"Checking grades across {len(selected)} timelines",
            xcheck_scan(selected, use_groups, ctx))
        if outcome == "cancelled":
            log("Colour Cross Check cancelled -- nothing was changed.")
            return
        if outcome == "error":
            log(f"Colour Cross Check -- the scan failed:\n{result}")
            return
        conflicts, stats = result
        # Every LUT export failing (project closed mid-scan, Resolve busy)
        # would leave a result built from node tools alone -- complete-
        # looking but blind to colour -- so refuse it.
        if stats["unreadable"] * 2 > stats["uses"]:
            log(f"  Aborted -- {stats['unreadable']} of {stats['uses']} clip"
                f" grade(s) couldn't be read. Nothing was changed.")
            summary_dialog("Colour Cross Check", [
                f"Resolve refused to export {stats['unreadable']} of"
                f" {stats['uses']} clip grades,",
                "so colour couldn't be compared. Nothing was changed.",
                "",
                "That happens when the project is closed or switched",
                "during the scan, or Resolve is busy (rendering, a",
                "settings window open). Try again once it's idle.",
            ])
            return
        log(f"  {len(conflicts)} of {stats['shared']} shared shot(s) are"
            f" graded differently ({stats['seconds']:.0f}s).")
        if stats["unreadable"]:
            log(f"  Note: {stats['unreadable']} clip grade(s) couldn't be"
                f" exported as a LUT -- they show as their own variants,"
                f" marked 'colour unreadable'.")
        if not conflicts:
            summary_dialog("Colour Cross Check", [
                "No grade differences found.",
                "",
                f"{stats['shared']} shot(s) are used in more than one of the"
                f" {len(selected)} timelines, and every use of each is graded"
                f" the same.",
            ])
            return

        while True:
            if not xcheck_picker(project, conflicts, ctx):
                log("Colour Cross Check cancelled -- nothing was changed.")
                return
            action = xcheck_review_dialog(conflicts, ctx["choices"])
            if action[0] == "back":
                continue
            if action[0] == "cancel":
                log("Colour Cross Check cancelled -- nothing was changed.")
                return
            keep_versions = action[1]
            break

        now_open, _, _ = get_context()
        try:
            same_project = bool(now_open) and (
                (now_open.GetUniqueId() or now_open.GetName()) == project_key)
        except Exception:
            same_project = False
        if not same_project:
            log("Colour Cross Check -- the project was closed or switched"
                " since the scan. Nothing was changed.")
            summary_dialog("Colour Cross Check", [
                "The project was closed or switched since the scan,",
                "so the clips it found no longer exist. Nothing was",
                "changed -- open the project and run it again.",
            ])
            return

        log(f"Colour Cross Check -- applying {len(ctx['choices'])} choice(s)...")
        report = {}
        outcome, result = xcheck_progress(
            f"Applying {len(ctx['choices'])} chosen grade(s)",
            xcheck_apply(project, conflicts, ctx["choices"], ctx,
                         keep_versions, report))
        totals = report.get("totals") or {"matched": 0, "differs": 0,
                                          "failed": 0, "untouched": 0}
        body = report.get("body") or []
        header = [f"{totals['matched']} clip(s) now match their chosen grade."]
        if outcome != "done":
            header.insert(0, "STOPPED PART-WAY -- only what's listed changed."
                          if outcome == "cancelled"
                          else "FAILED PART-WAY -- details in the log.")
            if report.get("current"):
                name, matched, n_targets = report["current"]
                body.append(f"{name}: stopped after {matched} of {n_targets}"
                            f" clip(s)")
            if outcome == "error":
                log(f"Colour Cross Check -- apply failed:\n{result}")
            for ci in sorted(ctx["choices"]):
                if not any(line.startswith(conflicts[ci]["name"] + ":")
                           for line in body):
                    body.append(f"{conflicts[ci]['name']}: not reached --"
                                f" unchanged")
        if totals["differs"] or totals["failed"] or totals["untouched"]:
            header.append(f"{totals['differs']} still differ,"
                          f" {totals['failed']} failed,"
                          f" {totals['untouched']} left untouched"
                          f" -- details below.")
        if keep_versions:
            header.append("Old grades are kept as local versions on each"
                          " clip.")
        skipped = len(conflicts) - len(ctx["choices"])
        if skipped:
            body += ["", f"{skipped} shot(s) skipped -- unchanged."]
        report_dialog("Colour Cross Check -- Done", header, body)
    finally:
        _xcheck_restore(project, snapshot, ctx["moved"])
        shutil.rmtree(tmp, ignore_errors=True)


PHOTOGRAPHER_FOLDER_TEMPLATE = "TM - PHOTOGRAPHER - MONTH YEAR"


def _folders_with_direct_clips(folder, parent_label, out):
    """Every folder below the destination that holds clips DIRECTLY and
    is not itself a photographer folder. Returns [(folder, label, parent,
    clips)]. Containers are walked through; a container with loose clips
    of its own qualifies too (Comino_217909676 in the Malta tree)."""
    for child in folder.GetSubFolderList():
        name = child.GetName().strip()
        if _is_photographer_folder(child):
            continue
        clips = child.GetClipList() or []
        if clips:
            out.append((child, name, parent_label, clips))
        _folders_with_direct_clips(child, name, out)
    return out


def create_photographer_folders_dialog(media_pool):
    """Returns (folder_name, dest_name, preview) or (None, None, None)."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"name": None, "dest": None, "preview": True}

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER)
    source_parent = raw_folder or root
    dest_names = [f.GetName() for f in source_parent.GetSubFolderList()]

    dlg = dlg_disp.AddWindow(
        {
            "ID": "PhotogDlg",
            "WindowTitle": "Create Photographer Folders",
            "Geometry": [220, 200, 500, 250],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": "Photographer folder name (created"
                                      " under every location that holds"
                                      " clips)", "WordWrap": True,
                              "Weight": 0}),
                    ui.LineEdit({"ID": "PhotogName",
                                 "Text": PHOTOGRAPHER_FOLDER_TEMPLATE,
                                 "Weight": 0}),
                    ui.Label({"Text": f"Destination folder (inside"
                                      f" {source_parent.GetName()})",
                              "Weight": 0}),
                    ui.ComboBox({"ID": "PhotogDestCombo", "Weight": 0}),
                    ui.CheckBox({"ID": "PhotogPreview",
                                 "Text": "Preview only (report, move"
                                         " nothing)",
                                 "Checked": True, "Weight": 0}),
                    ui.Label({"ID": "PhotogWarn", "Text": "", "WordWrap": True,
                              "Weight": 0}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnPhotogCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnPhotogRun", "Text": "Create"}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    for name in dest_names:
        ditems["PhotogDestCombo"].AddItem(name)

    def on_run(_ev):
        name = (ditems["PhotogName"].Text or "").strip()
        dest = ditems["PhotogDestCombo"].CurrentText
        if not name or name == PHOTOGRAPHER_FOLDER_TEMPLATE:
            ditems["PhotogWarn"].Text = ("Type the real folder name, e.g."
                                         " TM - PAN - SEP 2026")
            return
        if not dest:
            ditems["PhotogWarn"].Text = "No destination folder selected."
            return
        if not PHOTOGRAPHER_FOLDER_RE.match(name):
            ditems["PhotogWarn"].Text = ("Note: house pattern is"
                                         " 'TM - NAME - MON YEAR'. Click"
                                         " Create again to use this name"
                                         " anyway.")
            if result.get("warned") != name:
                result["warned"] = name
                return
        result["name"], result["dest"] = name, dest
        result["preview"] = bool(ditems["PhotogPreview"].Checked)
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnPhotogRun.Clicked = on_run
    dlg.On.BtnPhotogCancel.Clicked = on_cancel
    dlg.On.PhotogDlg.Close = on_cancel
    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "photographer folders dialog")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["name"], result["dest"], result["preview"]


def on_create_photographer_folders(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return
    name, dest_name, preview = create_photographer_folders_dialog(media_pool)
    if not name:
        log("Create Photographer Folders cancelled.")
        return

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER) or root
    dest_folder = get_subfolder(raw_folder, dest_name)
    if not dest_folder:
        log(f"Destination folder '{dest_name}' not found.")
        return

    targets = _folders_with_direct_clips(dest_folder, dest_name, [])
    root_loose = len(dest_folder.GetClipList() or [])
    log(f"Create Photographer Folders -- '{name}' under '{dest_name}':"
        f" {len(targets)} folder(s) hold clips directly"
        + (f"; {root_loose} loose clip(s) sit at the destination root"
           f" and are left alone" if root_loose else "") + ".")

    rows, created, moved = [], 0, 0
    for folder, label, parent, clips in targets:
        existing = get_subfolder(folder, name)
        if preview:
            rows.append(f"{len(clips):>5}   {label}   [{parent}]"
                        + ("   (folder already exists)" if existing else ""))
            continue
        target = existing or media_pool.AddSubFolder(folder, name)
        if not target:
            rows.append(f"{len(clips):>5}   {label}   [{parent}]   FAILED to create folder")
            log(f"  FAILED creating '{name}' under '{label}'")
            continue
        if not existing:
            created += 1
        ok = False
        try:
            ok = bool(media_pool.MoveClips(list(clips), target))
        except Exception:
            ok = False
        if ok:
            moved += len(clips)
            rows.append(f"{len(clips):>5}   {label}   [{parent}]")
        else:
            rows.append(f"{len(clips):>5}   {label}   [{parent}]   FAILED to move clips")
            log(f"  FAILED moving {len(clips)} clip(s) in '{label}'")

    total_clips = sum(len(c) for _, _, _, c in targets)
    for r in rows:
        log("  " + r)
    if preview:
        header = [f"Would create '{name}' under {len(targets)} location(s)"
                  f" and move {total_clips} clip(s).",
                  "PREVIEW ONLY -- nothing was changed."]
    else:
        header = [f"Created {created} folder(s) named '{name}',"
                  f" moved {moved} of {total_clips} clip(s).",
                  "Clips   Location   [area]"]
        log(f"Done. {created} folder(s) created, {moved} clip(s) moved.")
    report_dialog("Create Photographer Folders", header, rows)

# ------------------------------------------------------------ Sort Old Footage
OLD_FOOTAGE_FOLDER = "ZZZ_OLD FOOTAGE"
OLD_RAW_FOLDERS = ("RAW-MEDIA", "RAW-FILES")   # looked for in this order
OLD_MODERN_FROM = 2024                          # shoots from this year on are "modern"
OLD_YEAR_RE = re.compile(r"(\d{4})\s*$")
OLD_UNDATED_RE = re.compile(r"^TM\s*[-–]", re.IGNORECASE)


def _old_shoot_key(name):
    """One key per shoot however the folder name is spaced or cased:
    "TM-BRENDAN 2023", "TM - Brendan  2023" and "TM – BRENDAN 2023" are
    the same shoot."""
    t = name.strip().upper().replace("–", "-")
    t = re.sub(r"\s*-\s*", " - ", t)
    return re.sub(r"\s+", " ", t)


def _old_year(name):
    m = OLD_YEAR_RE.search(name.strip())
    return int(m.group(1)) if m else None


def _old_raw_folder(media_pool):
    root = media_pool.GetRootFolder()
    for name in OLD_RAW_FOLDERS:
        found = find_folder_by_name(root, name)
        if found:
            return found
    return None


def scan_old_footage(raw_folder):
    """Every photographer folder under the raw folder, with where it sits.
    -> {"folders": [(folder, parent, [path names below raw])],
        "undated": [path text], "loose": [(path text, clips)]}
    The ZZZ_OLD FOOTAGE folder itself is never scanned, and photographer
    folders are never looked inside."""
    out = {"folders": [], "undated": [], "loose": []}

    def walk(folder, path):
        for child in folder.GetSubFolderList() or []:
            name = child.GetName().strip()
            if not path and name.upper() == OLD_FOOTAGE_FOLDER:
                continue
            here = path + [name]
            if _is_photographer_folder(child):
                out["folders"].append((child, folder, path))
                continue
            if OLD_UNDATED_RE.match(name):
                out["undated"].append(" / ".join(here))
                continue
            clips = len(child.GetClipList() or [])
            if clips:
                out["loose"].append((" / ".join(here), clips))
            walk(child, here)
    walk(raw_folder, [])
    return out


def old_footage_shoots(scan):
    """[{"key", "label", "year", "count"}], newest year first, then the
    shoot with the most locations."""
    shoots = {}
    for folder, _parent, _path in scan["folders"]:
        name = folder.GetName().strip()
        key = _old_shoot_key(name)
        entry = shoots.setdefault(key, {"key": key, "names": {}, "year": _old_year(name), "count": 0})
        entry["count"] += 1
        entry["names"][name] = entry["names"].get(name, 0) + 1
    out = []
    for entry in shoots.values():
        # the most used spelling; on a tie, the one already in house style
        entry["label"] = max(entry["names"], key=lambda n: (entry["names"][n], n.strip().upper() == entry["key"], n))
        out.append(entry)
    out.sort(key=lambda e: (-(e["year"] or 0), -e["count"], e["label"]))
    return out


def old_footage_plan(scan, keep_key, keep_modern):
    """Which photographer folders stay and which go to ZZZ_OLD FOOTAGE."""
    keep, move = [], []
    for item in scan["folders"]:
        name = item[0].GetName().strip()
        year = _old_year(name) or 0
        stays = _old_shoot_key(name) == keep_key or (keep_modern and year >= OLD_MODERN_FROM)
        (keep if stays else move).append(item)
    return keep, move


def _old_merge(media_pool, source, target):
    """Put everything in `source` into `target` (same name, already in
    ZZZ_OLD FOOTAGE from an earlier run). `source` is left empty."""
    ok = True
    clips = source.GetClipList() or []
    if clips:
        ok = bool(media_pool.MoveClips(list(clips), target)) and ok
    for sub in list(source.GetSubFolderList() or []):
        there = get_subfolder(target, sub.GetName())
        if there:
            ok = _old_merge(media_pool, sub, there) and ok
        else:
            ok = bool(media_pool.MoveFolders([sub], target)) and ok
    return ok


def _old_prune(media_pool, folder, keep_self, removed):
    """Delete every empty folder below `folder` (and `folder` itself unless
    keep_self). A folder is empty when it holds no clips, timelines or
    folders once its own empty subfolders have gone."""
    for sub in list(folder.GetSubFolderList() or []):
        _old_prune(media_pool, sub, False, removed)
    if keep_self or folder.GetClipList() or folder.GetSubFolderList():
        return
    name = folder.GetName()
    try:
        if media_pool.DeleteFolders([folder]):
            removed.append(name)
    except Exception:
        pass


def sort_old_footage_dialog(shoots, scan, raw_name):
    """-> (keep_key, keep_modern) or (None, None) when cancelled."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"key": None, "modern": False}
    dlg = dlg_disp.AddWindow(
        {"ID": "OldFootageDlg", "WindowTitle": "Sort Old Footage",
         "Geometry": [220, 200, 520, 250], "StyleSheet": PANEL_QSS},
        [ui.VGroup({"Spacing": 8}, [
            ui.Label({"Text": "Photographer & Shoot Date?", "Weight": 0}),
            ui.ComboBox({"ID": "OldShoot", "Weight": 0}),
            ui.CheckBox({"ID": "OldModern", "Weight": 0, "Checked": False,
                         "Text": f"Keep Modern Shoots ({OLD_MODERN_FROM} onwards)"}),
            ui.Label({"ID": "OldSummary", "Text": "", "WordWrap": True, "Weight": 0}),
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.Button({"ID": "BtnOldCancel", "Text": "Cancel"}),
                ui.Button({"ID": "BtnOldRun", "Text": "Sort"}),
            ]),
        ])])
    ditems = dlg.GetItems()
    for entry in shoots:
        ditems["OldShoot"].AddItem(f"{entry['label']}   ({entry['count']} location"
                                   f"{'' if entry['count'] == 1 else 's'})")

    def chosen():
        index = int(ditems["OldShoot"].CurrentIndex or 0)
        return shoots[min(max(index, 0), len(shoots) - 1)]["key"]

    def refresh(_ev=None):
        _keep, move = old_footage_plan(scan, chosen(), bool(ditems["OldModern"].Checked))
        n_shoots = len({_old_shoot_key(f.GetName()) for f, _p, _x in move})
        ditems["OldSummary"].Text = (
            f"Everything else moves to {raw_name} / {OLD_FOOTAGE_FOLDER}:\n"
            f"{len(move)} photographer folder(s) from {n_shoots} shoot(s)."
            if move else "Nothing to move: every photographer folder would stay.")

    def on_run(_ev):
        result["key"], result["modern"] = chosen(), bool(ditems["OldModern"].Checked)
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.OldShoot.CurrentIndexChanged = guard(refresh)
    dlg.On.OldModern.Clicked = guard(refresh)
    dlg.On.BtnOldRun.Clicked = on_run
    dlg.On.BtnOldCancel.Clicked = on_cancel
    dlg.On.OldFootageDlg.Close = on_cancel
    refresh()
    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "sort old footage dialog")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["key"], result["modern"]


def sort_old_footage(media_pool, raw_folder, scan, keep_key, keep_modern):
    """Move every photographer folder that isn't kept into ZZZ_OLD FOOTAGE
    inside the raw folder, rebuilding the location folders above it, then
    delete every empty folder under the raw folder. -> report dict."""
    keep, move = old_footage_plan(scan, keep_key, keep_modern)
    rep = {"kept": len(keep), "moved": [], "failed": [], "removed": []}
    if move:
        zzz = get_subfolder(raw_folder, OLD_FOOTAGE_FOLDER) or media_pool.AddSubFolder(raw_folder, OLD_FOOTAGE_FOLDER)
        made = {(): zzz}
        for folder, _parent, path in move:
            name = folder.GetName().strip()
            where = " / ".join(path) or raw_folder.GetName()
            try:
                target = zzz
                for depth in range(len(path)):
                    step = tuple(path[:depth + 1])
                    if step not in made:
                        made[step] = (get_subfolder(target, path[depth])
                                      or media_pool.AddSubFolder(target, path[depth]))
                    target = made[step]
                if not target:
                    raise RuntimeError("couldn't make the location folders")
                there = get_subfolder(target, name)
                ok = _old_merge(media_pool, folder, there) if there else bool(media_pool.MoveFolders([folder], target))
            except Exception as exc:
                ok, where = False, f"{where} ({exc})"
            (rep["moved"] if ok else rep["failed"]).append((name, where))
    try:
        media_pool.SetCurrentFolder(media_pool.GetRootFolder())   # never delete the folder on show
    except Exception:
        pass
    _old_prune(media_pool, raw_folder, True, rep["removed"])
    return rep


def on_sort_old_footage(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return
    raw_folder = _old_raw_folder(media_pool)
    if not raw_folder:
        log(f"Sort Old Footage: no {' or '.join(OLD_RAW_FOLDERS)} folder in the Media Pool.")
        return
    raw_name = raw_folder.GetName()
    scan = scan_old_footage(raw_folder)
    shoots = old_footage_shoots(scan)
    if not shoots:
        log(f"Sort Old Footage: no photographer folders (TM - NAME YEAR) found in {raw_name}."
            " Create Photographer Folders can make them.")
        return
    keep_key, keep_modern = sort_old_footage_dialog(shoots, scan, raw_name)
    if keep_key is None:
        log("Sort Old Footage cancelled.")
        return
    label = next(e["label"] for e in shoots if e["key"] == keep_key)
    log(f"Sort Old Footage -- keeping {label}"
        + (f" and every shoot from {OLD_MODERN_FROM} on" if keep_modern else "") + ".")
    rep = sort_old_footage(media_pool, raw_folder, scan, keep_key, keep_modern)

    header = [f"Kept: {label}" + (f" and every shoot from {OLD_MODERN_FROM} on" if keep_modern else "")
              + f" ({rep['kept']} photographer folder(s) left where they were).",
              f"Moved {len(rep['moved'])} photographer folder(s) to {raw_name} / {OLD_FOOTAGE_FOLDER}."]
    if rep["failed"]:
        header.append(f"{len(rep['failed'])} couldn't be moved -- see the list.")
    header.append(f"Deleted {len(rep['removed'])} empty folder(s).")
    body = []
    if rep["moved"]:
        body.append("MOVED TO " + OLD_FOOTAGE_FOLDER)
        body += [f"   {name}   [{where}]" for name, where in sorted(rep["moved"], key=lambda x: (x[1], x[0]))]
    if rep["failed"]:
        body += ["", "COULDN'T MOVE (left where it was)"]
        body += [f"   {name}   [{where}]" for name, where in rep["failed"]]
    if scan["undated"]:
        body += ["", "LEFT ALONE: starts with TM - but has no year, so it can't be sorted"]
        body += [f"   {p}" for p in scan["undated"]]
    if scan["loose"]:
        body += ["", "LEFT ALONE: clips sitting in a location with no photographer folder"
                     " (Create Photographer Folders can fix these)"]
        body += [f"   {n:>5} clip(s)   {p}" for p, n in scan["loose"]]
    if rep["removed"]:
        body += ["", "EMPTY FOLDERS DELETED"] + [f"   {n}" for n in rep["removed"]]
    for line in header:
        log("  " + line)
    report_dialog("Sort Old Footage", header, body)


def clip_count_dialog(media_pool):
    """Pick the destination to count. Returns its name or None."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"dest": None}

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER)
    source_parent = raw_folder or root
    dest_names = [f.GetName() for f in source_parent.GetSubFolderList()]

    dlg = dlg_disp.AddWindow(
        {
            "ID": "ClipCountDlg",
            "WindowTitle": "Clip Count",
            "Geometry": [220, 220, 460, 170],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": f"Destination folder (inside"
                                      f" {source_parent.GetName()})"}),
                    ui.ComboBox({"ID": "ClipCountDestCombo"}),
                    ui.Label({"ID": "ClipCountWarn", "Text": ""}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnClipCountCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnClipCountRun", "Text": "Count"}),
                    ]),
                ],
            )
        ],
    )

    ditems = dlg.GetItems()
    for name in dest_names:
        ditems["ClipCountDestCombo"].AddItem(name)

    def on_run(_ev):
        dest = ditems["ClipCountDestCombo"].CurrentText
        if not dest:
            ditems["ClipCountWarn"].Text = "No destination folder selected."
            return
        result["dest"] = dest
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnClipCountRun.Clicked = on_run
    dlg.On.BtnClipCountCancel.Clicked = on_cancel
    dlg.On.ClipCountDlg.Close = on_cancel

    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "clip count dialog")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["dest"]


def on_clip_count(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return

    dest_name = clip_count_dialog(media_pool)
    if not dest_name:
        log("Clip Count cancelled.")
        return

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER) or root
    dest_folder = get_subfolder(raw_folder, dest_name)
    if not dest_folder:
        log(f"Destination folder '{dest_name}' not found.")
        return

    log(f"Counting clips per location under '{dest_name}'...")
    rows = collect_clip_count_rows(dest_folder, dest_name, [])
    rows.sort(key=lambda r: (r[0], r[1].lower()))
    total_clips = sum(r[0] for r in rows)
    n_locations = sum(1 for r in rows if not r[1].endswith("-- loose footage"))

    def fmt(row):
        c, label, parent = row
        return f"{c:>5}   {label}" + (f"   [{parent}]" if parent else "")

    log(f"Clip Count -- {dest_name}: {n_locations} location(s),"
        f" {total_clips} clip(s). Fewest first:")
    for row in rows:
        log("  " + fmt(row))

    header = [
        f"Destination: {dest_name}",
        f"Locations: {n_locations}   Total clips: {total_clips}"
        + (f"   Average: {total_clips / n_locations:.0f}" if n_locations else ""),
        "Fewest first. [brackets] = the area the location sits in.",
    ]
    report_dialog("Clip Count", header, [fmt(r) for r in rows])


import time as _time

WR_GAP_OPTIONS = (15, 30, 60)      # seconds between neighbourhoods / themes
WR_GAP_DEFAULT = 30
WR_SLATE_SECONDS = 5               # theme slate / "no footage" slate length
WR_EXTRAS_LABEL = "Not in shoot notes"
WR_THEME_FOLDER_RE = re.compile(r"^Theme\s+(\d+)\s+-")


def _wr_usable(mpi):
    """Real footage only: no music/VO, stills, graphics or titles -- and no
    timelines, so an earlier reel sitting in a bin is never laid into a
    new one."""
    if is_excluded_extra(mpi):
        return False
    try:
        if "timeline" in (mpi.GetClipProperty("Type") or "").lower():
            return False
    except Exception:
        pass
    return True


def _wr_gather_clips(folder, out=None):
    """Every usable clip in a POI folder: the folder's own clips first,
    then each subfolder (photographer folders) in name order. Clips are
    sorted by name within a folder -- camera file names are sequential, so
    that is shooting order, and the Media Pool's own order isn't
    guaranteed."""
    if out is None:
        out = []
    clips = [m for m in (folder.GetClipList() or []) if _wr_usable(m)]
    out.extend(sorted(clips, key=lambda m: (m.GetName() or "").lower()))
    for sub in sorted(folder.GetSubFolderList(), key=lambda f: f.GetName().lower()):
        _wr_gather_clips(sub, out)
    return out


def _wr_theme_head(theme):
    """'Palma — Golden stone...' -> 'Palma'; SC themes come back whole."""
    return theme["name"].split("\u2014")[0].strip()


def _wr_sorted_name(poi):
    """The folder name Sort by Shoot Notes gives a POI."""
    return f"{poi['label']} - {poi['title'].split(' (')[0].strip()}"


def _wr_collect(dest_folder, themes):
    """Find the POI folders under a destination, sorted or not.

    Returns (assigned, loose):
      assigned -- [(folder, theme, poi)] read straight off an already
                  sorted layout ('Theme 2 - Food/POI 2.3 - Naschmarkt'):
                  the structure is authoritative, no matching needed.
      loose    -- POI folders that still need matching against the notes
                  (an unsorted destination, or whatever sits in EXTRAS).
    Unlike the Sort collector, this walks INTO Theme and EXTRAS folders."""
    by_num = {t["num"]: t for t in themes}
    assigned, loose = [], []

    def walk(container):
        for child in container.GetSubFolderList():
            name = child.GetName().strip()
            m = WR_THEME_FOLDER_RE.match(name)
            theme = by_num.get(int(m.group(1))) if m else None
            if theme is not None:
                lookup = {}
                for poi in theme["pois"]:
                    lookup.setdefault(_wr_sorted_name(poi), poi)
                for sub in child.GetSubFolderList():
                    poi = lookup.get(sub.GetName().strip())
                    if poi is not None:
                        assigned.append((sub, theme, poi))
                    else:
                        classify(sub)
            else:
                classify(child)

    def classify(folder):
        name = folder.GetName().strip()
        if name == SORT_EXTRAS_NAME or CONTAINER_MARKER_RE.search(name) \
                or WR_THEME_FOLDER_RE.match(name):
            walk(folder)
        elif is_poi_folder(folder) or is_leaf_folder(folder):
            loose.append(folder)
        else:
            walk(folder)

    walk(dest_folder)
    return assigned, loose


def _wr_general_theme(folder_name, themes):
    """A general-footage bin ('General Gothic Quarter', 'gozo general')
    belongs to the neighbourhood or theme whose own name it carries.
    Returns the theme or None."""
    bare_words = [w for w in _sort_norm(folder_name).split() if w != "general"]
    bare = " ".join(bare_words)
    # 'Malta general' is destination-level footage, not a theme's: anything
    # left after removing the destination's own name is what has to match.
    if not bare or all(w in SORT_EXTRA_GENERIC or len(w) < 4 for w in bare_words):
        return None
    best, best_tier = None, 0
    for theme in themes:
        cands = [_wr_theme_head(theme)]
        if theme.get("_nbh_folder"):
            cands.append(theme["_nbh_folder"])
        for cand in cands:
            tier = _sort_match_tier(bare, cand)
            if tier > best_tier:
                best, best_tier = theme, tier
    return best if best_tier >= 2 else None


def plan_writers_reel(themes, loose_folders, nbh_tokens=None, assigned=None):
    """Pure planning: place every bin against the notes and lay the groups
    out in notes order. Returns (groups, extras):
      groups: [{"theme", "label", "general": [folders],
                "pois": [{"poi", "folders": [...]}]}]
      extras: [folders]
    POIs are keyed by identity, never by label: notes can repeat a label
    ('Contingency POI' twice in one theme, a duplicated 'Item 1.2')."""
    by_poi, general, extras = {}, {}, []
    for folder, theme, poi in (assigned or []):
        by_poi.setdefault(id(poi), []).append((5, folder))   # structure beats matching
    for folder in loose_folders:
        tier, theme, poi = _sort_best_match(folder.GetName(), themes,
                                            nbh_tokens=nbh_tokens)
        if poi is not None:
            by_poi.setdefault(id(poi), []).append((tier, folder))
            continue
        home = None
        if "general" in _sort_norm(folder.GetName()).split():
            home = _wr_general_theme(folder.GetName(), themes)
        if home is not None:
            general.setdefault(home["num"], []).append(folder)
        else:
            extras.append(folder)

    groups = []
    for theme in themes:
        entry = {"theme": theme, "label": theme["name"],
                 "general": sorted(general.get(theme["num"], []),
                                   key=lambda f: f.GetName().lower()),
                 "pois": []}
        for poi in theme["pois"]:
            hits = by_poi.get(id(poi), [])
            folders = [f for _t, f in sorted(hits, key=lambda h: (-h[0], h[1].GetName().lower()))]
            entry["pois"].append({"poi": poi, "folders": folders})
        groups.append(entry)
    return groups, extras


def _wr_poi_label(poi, theme):
    return f"{poi['label']} - {poi['title'][:40]} - {_wr_theme_head(theme)[:30]}"


def _wr_fmt_seconds(seconds):
    seconds = int(round(seconds))
    h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def _wr_timeline_frames(mpi, fps):
    """How many TIMELINE frames a full clip will occupy. A 59.94 slow-mo
    clip in a 29.97 timeline takes half its source frame count; a 25p clip
    takes more. Used for the preview estimate and as a fallback only --
    when building, positions come from the timeline itself."""
    frames = clip_frames(mpi)
    if frames <= 0:
        return 0
    try:
        clip_fps = float(mpi.GetClipProperty("FPS") or 0)
    except Exception:
        clip_fps = 0
    if clip_fps > 0 and abs(clip_fps - fps) > 0.01:
        return max(1, int(round(frames / clip_fps * fps)))
    return frames


def _wr_folder_contains(parent, target_id):
    try:
        if parent.GetUniqueId() == target_id:
            return True
    except Exception:
        return False
    return any(_wr_folder_contains(sub, target_id) for sub in parent.GetSubFolderList())


def build_writers_reel(project, media_pool, groups, extras, params, raw_folder=None):
    """Create and fill the reel timeline (or, in preview, just measure it).
    Returns a stats dict for the report."""
    preview = params["preview"]
    stats = {"timeline": None, "groups": [], "extras": [], "placed": 0,
             "failed": 0, "frames": 0, "missing": 0, "fps": 29.97,
             "mixed_fps": 0, "discontinuities": 0}

    new_tl = template_clip = None
    cursor = 0
    existing_titles = {}
    if not preview:
        # A timeline is created in whichever bin is selected. Never leave
        # the reel inside the footage bins it was built from.
        try:
            current = media_pool.GetCurrentFolder()
            if raw_folder is not None and current is not None and \
                    _wr_folder_contains(raw_folder, current.GetUniqueId()):
                media_pool.SetCurrentFolder(media_pool.GetRootFolder())
                log("  (a footage bin was selected -- the reel is created in"
                    " the Media Pool's top level instead)")
        except Exception:
            pass
        tl_name = unique_timeline_name(project, params["tl_name"])
        new_tl = media_pool.CreateEmptyTimeline(tl_name)
        if not new_tl:
            log(f"Could not create timeline '{tl_name}'.")
            return None
        project.SetCurrentTimeline(new_tl)
        log(f"Created '{tl_name}'. Applying timeline settings...")
        verify_and_fix_timeline_settings(new_tl, TIMELINE_SETTINGS)
        try:
            stats["fps"] = float(new_tl.GetSetting("timelineFrameRate") or 29.97)
        except Exception:
            pass
        all_clips_by_name = {}
        walk_media_pool_folder(media_pool.GetRootFolder(), [], {}, all_clips_by_name)
        template_clip = find_template_clip_by_name(all_clips_by_name, LT_TITLE_TEMPLATE_NAME)
        if template_clip:
            ensure_video_track(new_tl, LT_TITLE_VIDEO_TRACK)
        else:
            log(f"No '{LT_TITLE_TEMPLATE_NAME}' clip in the Media Pool -- the"
                f" reel will be laid out without slates or lower thirds.")
        cursor = int(new_tl.GetStartFrame())
        stats["timeline"] = tl_name
    fps = stats["fps"]
    start = cursor
    gap_frames = int(round(params["gap_seconds"] * fps))
    slate_frames = int(round(WR_SLATE_SECONDS * fps))

    def title(text, at, frames):
        """Lower third / slate over [at, at+frames). If Resolve caps a
        title at the template's own length, further copies are tiled on
        until the whole span is covered."""
        if preview or not template_clip or frames <= 0:
            return
        covered = 0
        for _ in range(400):
            if covered >= frames:
                break
            ok = apply_lower_third(media_pool, existing_titles, template_clip,
                                   text, at + covered, frames - covered,
                                   LT_TITLE_VIDEO_TRACK)
            item = existing_titles.get(at + covered)
            try:
                got = int(item.GetDuration()) if item is not None else 0
            except Exception:
                got = frames - covered
            if not ok or got <= 0:
                break
            covered += got

    def marker(at, colour, name, note=""):
        if preview or not new_tl:
            return
        try:
            new_tl.AddMarker(at - start, colour, name, note, 1)
        except Exception:
            pass

    def append(clips, at):
        """Lay clips back to back from 'at'. Returns (frames used, clips
        placed). Positions are never predicted from source frame counts:
        the first clip is placed at 'at', the rest are appended after it
        the way Insert Selected Clips to Timeline does, and the real end
        is read back from the timeline -- so mixed frame rates can't open
        gaps or cause overlaps."""
        usable, predicted = [], 0
        for mpi in clips:
            frames = clip_frames(mpi)
            if frames <= 0:
                stats["failed"] += 1
                continue
            tl_frames = _wr_timeline_frames(mpi, fps)
            if tl_frames != frames:
                stats["mixed_fps"] += 1
            usable.append((mpi, frames))
            predicted += tl_frames
        if preview or not usable:
            stats["placed"] += len(usable) if preview else 0
            return predicted if preview else 0, len(usable) if preview else 0

        first_mpi, first_frames = usable[0]
        placed_items = media_pool.AppendToTimeline([{
            "mediaPoolItem": first_mpi, "trackIndex": 1, "recordFrame": at,
            "startFrame": 0, "endFrame": first_frames}]) or []
        if not placed_items:
            stats["failed"] += len(usable)
            log(f"  Failed to append: {first_mpi.GetName()}"
                f" (+{len(usable) - 1} after it)")
            return 0, 0
        if len(usable) > 1:
            rest = media_pool.AppendToTimeline([
                {"mediaPoolItem": mpi, "startFrame": 0, "endFrame": frames}
                for mpi, frames in usable[1:]]) or []
            if len(rest) != len(usable) - 1:
                stats["failed"] += len(usable) - 1 - len(rest)
                log(f"  {len(usable) - 1 - len(rest)} clip(s) failed to append")
            placed_items.extend(rest)
        stats["placed"] += len(placed_items)

        end = at + predicted
        try:
            end = max(int(it.GetEnd()) for it in placed_items)
            # sanity: the batch should butt straight up against the first clip
            if len(placed_items) > 1 and \
                    int(placed_items[1].GetStart()) != int(placed_items[0].GetEnd()):
                stats["discontinuities"] += 1
        except Exception:
            pass
        return max(0, end - at), len(placed_items)

    def lay(folders, label, at, marker_colour, marker_name, marker_note=""):
        clips = []
        for folder in folders:
            clips.extend(_wr_gather_clips(folder))
        used, n = append(clips, at)
        if used > 0:
            title(label, at, used)
            marker(at, marker_colour, marker_name, marker_note)
        return used, n

    for gi, group in enumerate(groups):
        theme = group["theme"]
        head = _wr_theme_head(theme)
        gstat = {"label": group["label"], "clips": 0, "frames": 0, "pois": []}
        marker(cursor, "Blue", head, group["label"])
        title(head, cursor, slate_frames)
        cursor += slate_frames

        for folder in group["general"]:
            used, n = lay([folder], f"General - {head}", cursor, "Cyan", folder.GetName())
            gstat["pois"].append({"label": f"General ({folder.GetName()})",
                                  "clips": n, "frames": used, "missing": False})
            gstat["clips"] += n; gstat["frames"] += used
            cursor += used

        for entry in group["pois"]:
            poi = entry["poi"]
            label = _wr_poi_label(poi, theme)
            row = f"{poi['label']} - {poi['title'][:40]}"
            used, n = lay(entry["folders"], label, cursor, "Green", poi["label"],
                          poi["title"]) if entry["folders"] else (0, 0)
            if n == 0:
                # no bin at all, or a matched bin with nothing usable in it
                why = "NO FOOTAGE" if not entry["folders"] else "NO FOOTAGE (empty bin)"
                marker(cursor, "Red", f"{why}: {poi['label']}", poi["title"])
                title(f"{label}  --  {why}", cursor, slate_frames)
                cursor += slate_frames
                stats["missing"] += 1
                gstat["pois"].append({"label": row, "clips": 0, "frames": 0,
                                      "missing": why})
                continue
            cursor += used
            gstat["pois"].append({"label": row, "clips": n, "frames": used, "missing": False})
            gstat["clips"] += n; gstat["frames"] += used

        stats["groups"].append(gstat)
        if gi < len(groups) - 1 or extras:
            cursor += gap_frames

    if extras:
        marker(cursor, "Yellow", WR_EXTRAS_LABEL)
        title(WR_EXTRAS_LABEL, cursor, slate_frames)
        cursor += slate_frames
        for folder in extras:
            used, n = lay([folder], folder.GetName(), cursor, "Yellow", folder.GetName())
            stats["extras"].append({"label": folder.GetName(), "clips": n, "frames": used})
            cursor += used

    stats["frames"] = cursor - start
    return stats


def writers_reel_report(stats, params, preview):
    fps = stats["fps"]
    total_clips = sum(g["clips"] for g in stats["groups"]) + sum(e["clips"] for e in stats["extras"])
    header = [
        (f"PREVIEW -- nothing was built. The reel would be:" if preview
         else f"Built '{stats['timeline']}'."),
        f"{len(stats['groups'])} group(s), {total_clips} clip(s),"
        f" runtime {_wr_fmt_seconds(stats['frames'] / fps)},"
        f" {stats['missing']} POI(s) with no footage"
        + (f", {stats['failed']} failed" if stats["failed"] else ""),
    ]
    if stats["mixed_fps"]:
        header.append(f"{stats['mixed_fps']} clip(s) aren't at the timeline's"
                      f" frame rate -- they play in real time, laid back to back.")
    if stats["discontinuities"]:
        header.append(f"Check the timeline: {stats['discontinuities']} group(s)"
                      f" didn't land back to back.")
    body = []
    for g in stats["groups"]:
        body.append(f"{g['label'][:60]}: {g['clips']} clip(s), {_wr_fmt_seconds(g['frames'] / fps)}")
        for p in g["pois"]:
            if p["missing"]:
                body.append(f"     {p['label']}: {p['missing']}")
            else:
                body.append(f"     {p['label']}: {p['clips']} clip(s), {_wr_fmt_seconds(p['frames'] / fps)}")
        body.append("")
    if stats["extras"]:
        body.append(f"{WR_EXTRAS_LABEL}: {sum(e['clips'] for e in stats['extras'])} clip(s)")
        for e in stats["extras"]:
            body.append(f"     {e['label']}: {e['clips']} clip(s), {_wr_fmt_seconds(e['frames'] / fps)}")
    return header, body


def writers_reel_dialog(project, media_pool):
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"params": None}
    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER)
    source_parent = raw_folder or root
    dest_names = [f.GetName() for f in source_parent.GetSubFolderList()
                  if not f.GetName().lower().startswith("theme")
                  and f.GetName() != SORT_EXTRAS_NAME]
    dlg = dlg_disp.AddWindow(
        {
            "ID": "WRDlg",
            "WindowTitle": "Writer's Reel Layout",
            "Geometry": [200, 180, 500, 380],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": "Client"}),
                    ui.ComboBox({"ID": "WRClientCombo"}),
                    ui.Label({"Text": "Shoot notes (.docx)"}),
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.LineEdit({"ID": "WRNotesPath",
                                     "PlaceholderText": "Path to the shoot notes"}),
                        ui.Button({"ID": "BtnWRBrowse", "Text": "Browse", "Weight": 0}),
                    ]),
                    ui.Label({"Text": f"Destination folder (inside"
                                      f" {source_parent.GetName()})"}),
                    ui.ComboBox({"ID": "WRDestCombo"}),
                    ui.Label({"Text": "Timeline name (blank = '<destination> -"
                                      " Writers Reel - <date>')"}),
                    ui.LineEdit({"ID": "WRName", "PlaceholderText": "auto"}),
                    ui.Label({"Text": "Gap between neighbourhoods / themes"}),
                    ui.ComboBox({"ID": "WRGapCombo"}),
                    ui.CheckBox({"ID": "WRPreview",
                                 "Text": "Preview only -- report, build nothing",
                                 "Checked": True}),
                    ui.Label({"ID": "WRWarn", "Text": ""}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnWRCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnWRRun", "Text": "Run"}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    ditems["WRClientCombo"].AddItem("Skyscanner -- lay out by theme")
    ditems["WRClientCombo"].AddItem("Expedia -- lay out by neighbourhood")
    for name in dest_names:
        ditems["WRDestCombo"].AddItem(name)
    for secs in WR_GAP_OPTIONS:
        ditems["WRGapCombo"].AddItem(f"{secs} seconds")
    ditems["WRGapCombo"].CurrentIndex = WR_GAP_OPTIONS.index(WR_GAP_DEFAULT)

    def on_browse(_ev):
        try:
            path = fusion.RequestFile()
            if path:
                ditems["WRNotesPath"].Text = str(path)
        except Exception:
            ditems["WRWarn"].Text = "File browser unavailable -- paste the path."

    def on_run(_ev):
        notes_path = (ditems["WRNotesPath"].Text or "").strip()
        if not notes_path or not os.path.isfile(notes_path):
            ditems["WRWarn"].Text = "Shoot notes file not found -- check the path."
            return
        if not notes_path.lower().endswith(".docx"):
            ditems["WRWarn"].Text = "Shoot notes must be .docx."
            return
        dest_name = ditems["WRDestCombo"].CurrentText
        if not dest_name:
            ditems["WRWarn"].Text = "No destination folder selected."
            return
        client_text = ditems["WRClientCombo"].CurrentText or ""
        gap_text = ditems["WRGapCombo"].CurrentText or f"{WR_GAP_DEFAULT} seconds"
        name = (ditems["WRName"].Text or "").strip()
        result["params"] = {
            "client": "expedia" if client_text.startswith("Expedia") else "skyscanner",
            "notes_path": notes_path,
            "dest_name": dest_name,
            "tl_name": name or f"{dest_name} - Writers Reel - {_time.strftime('%Y-%m-%d')}",
            "gap_seconds": int(gap_text.split()[0]),
            "preview": bool(ditems["WRPreview"].Checked),
        }
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnWRBrowse.Clicked = guard(on_browse)
    dlg.On.BtnWRRun.Clicked = guard(on_run)
    dlg.On.BtnWRCancel.Clicked = on_cancel
    dlg.On.WRDlg.Close = on_cancel
    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "writers reel dialog")
    dlg.Hide()
    release_log_widget()
    return result["params"]


def on_writers_reel(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return
    params = writers_reel_dialog(project, media_pool)
    if not params:
        log("Writer's Reel Layout cancelled.")
        return

    client = params["client"]
    try:
        if client == "expedia":
            destination, themes = parse_bex_shoot_notes(params["notes_path"])
        else:
            destination, themes = parse_shoot_notes(params["notes_path"])
    except ImportError:
        log("python-docx is not installed in Resolve's Python.")
        return
    except Exception:
        log("Could not parse the shoot notes:\n" + traceback.format_exc())
        return
    if not themes:
        log("No theme / neighbourhood rows found -- is this the right"
            " client's shoot-notes document?")
        return
    kind = "neighbourhood(s)" if client == "expedia" else "theme(s)"
    log(f"Writer's Reel -- notes parsed ({client}): '{destination}',"
        f" {len(themes)} {kind}, {sum(len(t['pois']) for t in themes)} POI(s).")

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER) or root
    dest_folder = get_subfolder(raw_folder, params["dest_name"])
    if not dest_folder:
        log(f"Destination folder '{params['dest_name']}' not found.")
        return
    assigned, loose = _wr_collect(dest_folder, themes)
    log(f"Found {len(assigned) + len(loose)} POI folder(s) under"
        f" '{dest_folder.GetName()}'"
        + (f" ({len(assigned)} already sorted into theme folders)" if assigned else "")
        + ".")
    if not assigned and not loose:
        log("Nothing to lay out -- check the destination folder.")
        return

    SORT_EXTRA_GENERIC.clear()
    for source in (destination or "", params["dest_name"]):
        SORT_EXTRA_GENERIC.update(
            w for w in _sort_norm(source).split() if len(w) >= 4)
    nbh_tokens = None
    if client == "expedia":
        nbh_tokens = {
            theme["num"]: {w for w in _sort_norm(_wr_theme_head(theme)).split() if len(w) >= 4}
            for theme in themes}
    try:
        groups, extras = plan_writers_reel(themes, loose, nbh_tokens=nbh_tokens,
                                           assigned=assigned)
    finally:
        SORT_EXTRA_GENERIC.clear()
    for g in groups:
        hit = sum(1 for p in g["pois"] if p["folders"])
        log(f"  {g['label'][:60]}: {hit}/{len(g['pois'])} POI(s) with a bin,"
            f" {len(g['general'])} general bin(s)")
    if extras:
        log(f"  {WR_EXTRAS_LABEL}: " + ", ".join(f.GetName() for f in extras))

    stats = build_writers_reel(project, media_pool, groups, extras, params,
                               raw_folder=raw_folder)
    if stats is None:
        return
    header, body = writers_reel_report(stats, params, params["preview"])
    for line in header + body:
        log("  " + line)
    report_dialog("Writer's Reel Layout", header, body)


STEMS_FORMATS = (("MP3", "mp3"), ("WAV", "wav"))
STEMS_RENDER_TIMEOUT = 45 * 60     # seconds allowed per track before giving up
STEMS_POLL_SECONDS = 0.5


def _stems_safe_name(name):
    """A track name that is safe as a file name."""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "-", (name or "")).strip(" .")
    return cleaned


def plan_stems(tracks, skip_empty=True, prefix=""):
    """tracks: [(index, name, item_count)]. Returns (jobs, skipped):
      jobs    -- [(index, track_name, file_stem)], file stems unique
      skipped -- [(index, track_name)] empty tracks left out
    Two tracks with the same name (or no name) get their track number
    added so neither file overwrites the other."""
    jobs, skipped = [], []
    wanted = []
    for index, name, count in tracks:
        if skip_empty and count == 0:
            skipped.append((index, name))
            continue
        wanted.append((index, name))
    stems = [_stems_safe_name(name) or f"Audio {index}" for index, name in wanted]
    lowered = [s.lower() for s in stems]
    for (index, name), stem in zip(wanted, stems):
        if lowered.count(stem.lower()) > 1:
            stem = f"{stem} (A{index})"
        jobs.append((index, name, f"{prefix}{stem}"))
    return jobs, skipped


def _stems_pick_format(project, ext):
    """(format, codec) for a file extension, from what THIS Resolve offers.
    Returns (None, None) when the format isn't available."""
    try:
        formats = project.GetRenderFormats() or {}
    except Exception:
        formats = {}
    fmt = next((str(v) for v in formats.values() if str(v).lower() == ext), None)
    if not fmt:
        return None, None
    try:
        codecs = project.GetRenderCodecs(fmt) or {}
    except Exception:
        codecs = {}
    codec = next((str(v) for v in codecs.values()), None)
    return (fmt, codec) if codec else (None, None)


def run_export_stems(project, timeline, params, sleep=None):
    """Solo each audio track in turn and render it as its own audio-only
    file. Track on/off states and the render format are ALWAYS put back,
    whatever happens. Returns a list of result rows, or None if it could
    not start."""
    sleep = sleep or _time.sleep
    ext = params["ext"]
    dest = params["dest"]
    try:
        n_tracks = int(timeline.GetTrackCount("audio"))
    except Exception:
        n_tracks = 0
    if n_tracks == 0:
        log("That timeline has no audio tracks.")
        return None

    tracks, original = [], {}
    for i in range(1, n_tracks + 1):
        try:
            name = timeline.GetTrackName("audio", i) or ""
        except Exception:
            name = ""
        try:
            count = len(timeline.GetItemListInTrack("audio", i) or [])
        except Exception:
            count = 0
        try:
            original[i] = bool(timeline.GetIsTrackEnabled("audio", i))
        except Exception:
            original[i] = True
        tracks.append((i, name, count))

    prefix = f"{_stems_safe_name(timeline.GetName())} - " if params.get("prefix") else ""
    jobs, skipped = plan_stems(tracks, params.get("skip_empty", True), prefix)
    results = [{"index": i, "name": n, "file": None, "status": "skipped (empty track)"}
               for i, n in skipped]
    if not jobs:
        log("Nothing to export -- every audio track is empty.")
        return results

    fmt, codec = _stems_pick_format(project, ext)
    if not fmt:
        log(f"This Resolve doesn't offer {ext.upper()} as a render format."
            f" Pick the other format and run it again.")
        return None
    try:
        previous = project.GetCurrentRenderFormatAndCodec() or {}
    except Exception:
        previous = {}

    try:
        os.makedirs(dest, exist_ok=True)
    except Exception:
        log(f"Could not create the destination folder: {dest}")
        return None

    log(f"Export Stems -- '{timeline.GetName()}': {len(jobs)} track(s) to"
        f" {ext.upper()} in {dest}")
    log("  Resolve will look busy while each track renders.")
    try:
        if not project.SetCurrentRenderFormatAndCodec(fmt, codec):
            log(f"Resolve refused the {ext.upper()} render format ({fmt}/{codec}).")
            return None

        for index, name, stem in jobs:
            row = {"index": index, "name": name, "file": f"{stem}.{ext}", "status": "FAILED"}
            results.append(row)
            # --- solo: this track on, every other audio track off ---------
            for i in range(1, n_tracks + 1):
                try:
                    timeline.SetTrackEnable("audio", i, i == index)
                except Exception:
                    pass
            try:
                soloed = bool(timeline.GetIsTrackEnabled("audio", index)) and not any(
                    timeline.GetIsTrackEnabled("audio", i)
                    for i in range(1, n_tracks + 1) if i != index)
            except Exception:
                soloed = True
            if not soloed:
                row["status"] = "FAILED (could not solo the track)"
                log(f"  A{index} {name}: could not solo -- skipped")
                continue

            ok = project.SetRenderSettings({
                "SelectAllFrames": True,
                "TargetDir": dest,
                "CustomName": stem,
                "ExportVideo": False,
                "ExportAudio": True,
            })
            job_id = project.AddRenderJob() if ok else None
            if not job_id:
                row["status"] = "FAILED (Resolve would not queue the render)"
                log(f"  A{index} {name}: could not queue the render")
                continue

            project.StartRendering([job_id], False)
            waited = 0.0
            while project.IsRenderingInProgress():
                sleep(STEMS_POLL_SECONDS)
                waited += STEMS_POLL_SECONDS
                if waited > STEMS_RENDER_TIMEOUT:
                    try:
                        project.StopRendering()
                    except Exception:
                        pass
                    break
            try:
                status = project.GetRenderJobStatus(job_id) or {}
            except Exception:
                status = {}
            state = str(status.get("JobStatus", ""))
            if state == "Complete":
                row["status"] = "ok"
                path = os.path.join(dest, row["file"])
                try:
                    if os.path.isfile(path):
                        row["size"] = os.path.getsize(path)
                except Exception:
                    pass
            elif waited > STEMS_RENDER_TIMEOUT:
                row["status"] = "FAILED (timed out)"
            else:
                err = str(status.get("Error", "")).strip()
                row["status"] = f"FAILED ({state or 'no status'}{': ' + err if err else ''})"
            try:
                project.DeleteRenderJob(job_id)
            except Exception:
                pass
            log(f"  A{index} {name or '(unnamed)'} -> {row['file']}: {row['status']}")
    finally:
        # --- always put the timeline and render settings back ---------------
        for i, state in original.items():
            try:
                timeline.SetTrackEnable("audio", i, state)
            except Exception:
                pass
        try:
            if previous.get("format") and previous.get("codec"):
                project.SetCurrentRenderFormatAndCodec(previous["format"], previous["codec"])
            project.SetRenderSettings({"ExportVideo": True, "ExportAudio": True})
        except Exception:
            pass
    results.sort(key=lambda r: r["index"])
    return results


def export_stems_dialog(project):
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"params": None}
    names = []
    for i in range(1, int(project.GetTimelineCount()) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            names.append(tl.GetName())
    if not names:
        log("No timelines in this project.")
        return None
    current = project.GetCurrentTimeline()
    current_name = current.GetName() if current else names[0]

    dlg = dlg_disp.AddWindow(
        {
            "ID": "StemsDlg",
            "WindowTitle": "Export Stems",
            "Geometry": [220, 200, 500, 330],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": "Timeline"}),
                    ui.ComboBox({"ID": "StemsTimeline"}),
                    ui.Label({"Text": "Destination folder"}),
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.LineEdit({"ID": "StemsDest",
                                     "PlaceholderText": "Folder for the exported files"}),
                        ui.Button({"ID": "BtnStemsBrowse", "Text": "Browse", "Weight": 0}),
                    ]),
                    ui.Label({"Text": "Format"}),
                    ui.ComboBox({"ID": "StemsFormat"}),
                    ui.CheckBox({"ID": "StemsSkipEmpty",
                                 "Text": "Skip tracks with nothing on them",
                                 "Checked": True}),
                    ui.CheckBox({"ID": "StemsPrefix",
                                 "Text": "Put the timeline name in front of each"
                                         " file name",
                                 "Checked": False}),
                    ui.Label({"ID": "StemsWarn", "Text": "", "WordWrap": True}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnStemsCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnStemsRun", "Text": "Export"}),
                    ]),
                ],
            )
        ],
    )
    ditems = dlg.GetItems()
    for name in names:
        ditems["StemsTimeline"].AddItem(name)
    if current_name in names:
        ditems["StemsTimeline"].CurrentIndex = names.index(current_name)
    for label, _ext in STEMS_FORMATS:
        ditems["StemsFormat"].AddItem(label)

    def on_browse(_ev):
        try:
            path = fusion.RequestDir()
            if path:
                ditems["StemsDest"].Text = str(path)
        except Exception:
            ditems["StemsWarn"].Text = "Folder browser unavailable -- paste the path."

    def on_run(_ev):
        dest = os.path.expanduser((ditems["StemsDest"].Text or "").strip())
        if not dest:
            ditems["StemsWarn"].Text = "Choose a destination folder."
            return
        if os.path.exists(dest) and not os.path.isdir(dest):
            ditems["StemsWarn"].Text = "That path is a file, not a folder."
            return
        label = ditems["StemsFormat"].CurrentText or STEMS_FORMATS[0][0]
        result["params"] = {
            "timeline": ditems["StemsTimeline"].CurrentText,
            "dest": dest,
            "ext": dict(STEMS_FORMATS).get(label, "mp3"),
            "skip_empty": bool(ditems["StemsSkipEmpty"].Checked),
            "prefix": bool(ditems["StemsPrefix"].Checked),
        }
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnStemsBrowse.Clicked = guard(on_browse)
    dlg.On.BtnStemsRun.Clicked = guard(on_run)
    dlg.On.BtnStemsCancel.Clicked = on_cancel
    dlg.On.StemsDlg.Close = on_cancel
    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "export stems dialog")
    dlg.Hide()
    release_log_widget()
    return result["params"]


def on_export_stems(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return
    params = export_stems_dialog(project)
    if not params:
        log("Export Stems cancelled.")
        return
    timeline = None
    for i in range(1, int(project.GetTimelineCount()) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == params["timeline"]:
            timeline = tl
            break
    if not timeline:
        log(f"Timeline '{params['timeline']}' not found.")
        return
    previous_tl = project.GetCurrentTimeline()
    project.SetCurrentTimeline(timeline)      # renders always use the current timeline
    try:
        results = run_export_stems(project, timeline, params)
    finally:
        if previous_tl:
            try:
                project.SetCurrentTimeline(previous_tl)
            except Exception:
                pass
    if results is None:
        return

    done = [r for r in results if r["status"] == "ok"]
    failed = [r for r in results if r["status"].startswith("FAILED")]
    header = [
        f"Timeline: {params['timeline']}",
        f"{len(done)} track(s) exported to {params['ext'].upper()}"
        + (f", {len(failed)} FAILED" if failed else "")
        + f"  ->  {params['dest']}",
        "Track mutes and the render format were put back as they were.",
    ]
    body = []
    for r in results:
        size = f"  ({r['size'] / 1048576:.1f} MB)" if r.get("size") else ""
        target = f" -> {r['file']}" if r["file"] else ""
        body.append(f"A{r['index']:<3} {(r['name'] or '(unnamed)')[:28]:28}{target}  {r['status']}{size}")
    report_dialog("Export Stems", header, body)


SUBS_LINE_OPTIONS = (32, 37, 42)   # max characters per line
SUBS_LINE_DEFAULT = 42
SUBS_SINGLE_CHARS = 58             # the most a caption that sits on one line may run to
SUBS_SHAPES = ("Two lines",
               f"One line, up to {SUBS_SINGLE_CHARS} characters",
               f"One line up to {SUBS_SINGLE_CHARS}, two lines when longer")
SUBS_LANGUAGES = (("Auto detect", "AUTO_CAPTION_AUTO"), ("English", "AUTO_CAPTION_ENGLISH"),
                  ("Portuguese", "AUTO_CAPTION_PORTUGUESE"), ("Spanish", "AUTO_CAPTION_SPANISH"),
                  ("French", "AUTO_CAPTION_FRENCH"), ("German", "AUTO_CAPTION_GERMAN"),
                  ("Italian", "AUTO_CAPTION_ITALIAN"), ("Dutch", "AUTO_CAPTION_DUTCH"))
SUBS_LISTEN_CHARS = 20             # Resolve's own captions are kept short: finer timing
SUBS_PAUSE_SECONDS = 0.6           # a gap in the VO this long always ends a caption
SUBS_MIN_SECONDS = 1.0             # shortest time a caption stays up
SUBS_HOLD_SECONDS = 1.0            # a caption stays up this long after its last word, unless the next one starts first
SUBS_GAP_FRAMES = 0                # back-to-back captions touch, like Resolve's own
SUBS_TRANSCRIBE_TIMEOUT = 20 * 60  # the most a transcription that IS producing captions may take
SUBS_GRACE_QUICK = 15              # seconds to wait for captions after Resolve worked a while and returned
SUBS_GRACE_SLOW = 45               # ... or after it returned at once
# What the caption builder weighs when choosing where one caption ends.
SUBS_COST = {"caption": 4.0, "mid_phrase": 8.0, "weak_end": 8.0, "name_split": 8.0,
             "before_joiner": 3.0, "stub": 6.0, "stub_size": 0.6,
             "flash": 16.0, "flash_seconds": 1.5, "fragment": 5.0}
# Words a caption can comfortably start with when it has to be cut mid-sentence.
SUBS_JOINERS = {"and", "but", "or", "where", "which", "while", "when", "with", "from", "as",
                "then", "so", "because", "that", "who", "before", "after",
                "e", "mas", "ou", "onde", "que", "com", "quando", "para", "enquanto",
                "y", "pero", "donde", "cuando", "et", "mais", "où", "und", "oder", "wo"}
SUBS_ABBREVIATIONS = {"st", "mt", "dr", "mr", "mrs", "ms", "vs", "etc", "no", "approx",
                      "ave", "blvd", "jr", "sr", "us", "uk"}
SUBS_WEAK_WORDS = {
    "a", "an", "the", "of", "to", "in", "on", "at", "by", "for", "with", "from", "and",
    "or", "but", "as", "is", "its", "it's", "your", "our", "their", "this", "that", "into",
    "o", "os", "as", "um", "uma", "de", "do", "da", "dos", "das", "e", "em", "no", "na",
    "nos", "nas", "ao", "aos", "que", "para", "por", "com", "sem", "ou", "mas", "se", "ate",
    "pelo", "pela", "pelos", "pelas", "num", "numa", "mais", "seu", "sua", "seus", "suas",
    "sao", "como", "entre", "sobre", "este", "esta", "esse", "essa",
    "el", "la", "los", "las", "un", "una", "y", "en", "del", "le", "les", "des", "et",
}


# ---------------------------------------------------------------- script text
def _subs_utf8(raw):
    """Text from a helper program's output, whatever Python's locale is."""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return raw or ""


def _subs_pdf_text(path):
    """Text of a PDF. Uses pypdf when Resolve's Python has it; otherwise
    macOS's own PDF reader, so nothing has to be installed."""
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            reader = mod.PdfReader(path)
            return "\n".join((page.extract_text() or "") for page in reader.pages)
        except ImportError:
            continue
    jxa = ("ObjC.import('Quartz');function run(a){var d=$.PDFDocument.alloc"
           ".initWithURL($.NSURL.fileURLWithPath(a[0]));"
           "if(d.isNil()){return '';}return ObjC.unwrap(d.string);}")
    # Bytes in, decoded here: inside Resolve Python has no locale and would
    # read the reply as ASCII, which stops at the first curly quote.
    done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", jxa, path],
                          capture_output=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError("Could not read the PDF: " + _subs_utf8(done.stderr).strip()[:200])
    return _subs_utf8(done.stdout)


def _subs_clean_lines(text):
    """Raw text -> tidy lines. Some PDF readers hand a Google Docs export
    back one word per line; that is put back together sentence by sentence
    so 'a whole line nobody said' still means something."""
    text = text.replace("\r", "\n").replace("\f", "\n")
    for junk in ("\u00ad", "\u200b", "\u200c", "\u200d", "\ufeff"):
        text = text.replace(junk, "")
    text = re.sub(r"(\w)-[ \t]*\n[ \t]*(\w)", r"\1-\2", text)     # "laid-" / "back" split over a line
    text = re.sub(r"(?<=\w)\.\.(?![.\w])", ".", text)                 # a typed "stop.." is "stop."
    # An em dash is shown as a comma: "a colorful—and slightly gross—mosaic"
    # becomes "a colorful, and slightly gross, mosaic".
    # Whatever dash the document or the PDF reader used: em dash, bar,
    # two-em dash, a typed "--", or an en dash standing in for one. Plain
    # hyphens stay ("well-known"), and so does an en dash in "8–10".
    dashes = "".join(ch for ch in map(chr, range(0x2012, 0xFF0E))
                     if unicodedata.category(ch) == "Pd" and ch != "\u2013")
    text = re.sub(r"[ \t]*(?:[" + dashes + r"]+|(?<![-\w])--+(?![-\w])|(?<=\w)--+(?=\w))[ \t]*", ", ", text)
    text = re.sub(r"(?<![\d\s])[ \t]*\u2013[ \t]*(?!\d)|[ \t]+\u2013[ \t]+", ", ", text)
    text = re.sub(r"[ \t]+,", ",", text)
    text = re.sub(r",(?:[ \t]*,)+", ",", text)
    text = re.sub(r",[ \t]*([.!?;:])", r"\1", text)
    text = re.sub(r"([.!?;:])[ \t]*,[ \t]*", r"\1 ", text)
    text = re.sub(r"([(\[“])[ \t]*,[ \t]*", r"\1", text)
    text = re.sub(r"(?<!\S)#[^\W\d_]\w*,?(?!\S)", " ", text)      # hashtags are never VO
    lines = []
    for l in (re.sub(r"\s+", " ", l).strip() for l in text.split("\n")):
        if l.startswith(","):              # the dash opened this line: its comma belongs above
            l = l.lstrip(", ")
            if lines and lines[-1][-1:].isalnum():
                lines[-1] += ","
        if l:
            lines.append(l)
    if len(lines) >= 30 and sum(1 for l in lines if " " not in l) >= 0.7 * len(lines):
        joined = re.sub(r"(\w)- (\w)", r"\1-\2", " ".join(lines))
        return [l.strip() for l in re.split(r"(?<=[.!?…])[\"'”’)]*\s+(?=[\"'“‘(]*[A-Z\u00c0-\u00de0-9])", joined) if l.strip()]
    return [l for l in lines if not re.fullmatch(r"(page\s*)?\d{1,3}(\s*(/|of)\s*\d{1,3})?", l, re.I)]


def read_script_text(path):
    """The script's text, one entry per line, from a .pdf, .docx or .txt."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        text = _subs_pdf_text(path)
    elif ext == ".docx":
        from docx import Document
        text = "\n".join(p.text for p in _iter_doc_paragraphs(Document(path)))
    else:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    return _subs_clean_lines(text)


def _subs_spoken_lines(lines, heard_words):
    """(lines worth aligning, text set aside, how many lines were only
    partly kept). A script can carry a second
    language beside the one being voiced (an English source column next to
    the pt-BR translation), plus notes to the editor, and a PDF reader may
    hand the two columns back one after the other or read straight across
    both. Either way the test is the same: a word counts as voiced when it
    was heard right next to one of its neighbours on the line. A stretch
    of words that fail that test, with three or more ordinary words in it
    that were never heard anywhere in the VO, is the other language (or a
    note) and is taken out; whatever is left of the line goes on to be
    timed. Names don't count against a stretch, since 'Pike Place Market'
    is in both languages and transcribers mangle names."""
    vocab = {h["norm"] for h in heard_words}
    said = {(heard_words[n]["norm"], heard_words[n + 1]["norm"]) for n in range(len(heard_words) - 1)}
    kept, aside, parted = [], [], 0
    for line in lines:
        toks = line.split()
        norms = [_subs_norm(t) for t in toks]
        real = [i for i, n in enumerate(norms) if n]            # skip arrows, dashes, bullets
        ok = [False] * len(toks)
        for a, b in zip(real, real[1:]):
            if (norms[a], norms[b]) in said:
                ok[a] = ok[b] = True
        plain = [bool(n) and t.lstrip("\"'“‘([¿¡")[:1].islower() for t, n in zip(toks, norms)]
        # Stretches with no voiced ordinary word in them. Names don't break a
        # stretch ("From Pike Place Market and the Space Needle to ..." is one
        # stretch, not three), because a name is "heard" in either language.
        # A stretch is foreign when it holds 3+ ordinary words that turn up
        # nowhere in the VO at all.
        voiced = [ok[k] and plain[k] for k in range(len(toks))]
        cuts, i = [], 0
        while i < len(toks):
            if voiced[i]:
                i += 1
                continue
            j = i
            while j < len(toks) and not voiced[j]:
                j += 1
            a, b = i, j
            # names at either end that were heard right against the voiced
            # words beside them belong to those words, not to the stretch
            while b > a and b < len(toks) and ok[b - 1] and (norms[b - 1], norms[b]) in said:
                b -= 1
            while a < b and a > 0 and ok[a] and (norms[a - 1], norms[a]) in said:
                a += 1
            if sum(1 for k in range(a, b) if plain[k] and len(norms[k]) >= 2 and norms[k] not in vocab) >= 3:
                cuts.append([a, b])
            i = j
        if not cuts:
            kept.append(line)
            continue
        gone = set(k for a, b in cuts for k in range(a, b))
        rest = [k for k in range(len(toks)) if k not in gone]
        if any(ok[k] and plain[k] for k in rest):
            kept.append(" ".join(toks[k] for k in rest))
            aside.append(" ".join(toks[k] for k in sorted(gone)))
            parted += 1
        else:
            aside.append(line)
    return kept, [a for a in aside if a], parted


def _subs_norm(word):
    return re.sub(r"[^a-z0-9]", "", _fold_accents(word).lower())


def _subs_script_words(lines):
    """[{text, norm, line, sent, clause}] -- punctuation stays on the words."""
    words = []
    for li, line in enumerate(lines):
        for tok in line.split(" "):
            norm = _subs_norm(tok)
            if not norm:
                # a bare dash or bullet: keep a dash on the previous word, drop the rest
                if words and words[-1]["line"] == li and re.fullmatch(r"[–—-]+", tok):
                    words[-1]["text"] += " " + tok
                    words[-1]["clause"] = True
                continue
            bare = tok.rstrip("\"'”’)]")
            words.append({"text": tok, "norm": norm, "line": li,
                          "sent": bare.endswith((".", "!", "?", "…")),
                          "clause": bare.endswith((",", ";", ":", "—", "–"))})
    # "St. Stephen's", "U.S. dollars", "approx. 3 km" are not sentence ends
    for n, w in enumerate(words[:-1]):
        if w["sent"] and w["text"].rstrip("\"'”’)]").endswith("."):
            nxt = words[n + 1]["text"].lstrip("\"'“‘([")
            follows = words[n + 1]["line"] == w["line"]      # the next line may be a note, not the next word
            if w["norm"] in SUBS_ABBREVIATIONS or len(w["norm"]) == 1 or (follows and nxt[:1].islower()):
                w["sent"] = False
    return words


# ------------------------------------------------------------------ alignment
SUBS_PATH_CELLS = 12000000        # script words x heard words the version pass will take on (a few seconds)
# match: the script word was heard. swap: said, but heard as something else.
# unsaid: a heard word with no script word. skip: a word or two of script
# the VO didn't say (opening it, then per word). jump: leaving a column for
# another part of the script (one price, however far). A swap costs a
# little more than an unsaid word, so a name the transcriber mangled next to
# a jump is left as unsaid instead of being pinned on whatever script word
# happens to sit there.
SUBS_PATH_SCORES = {"match": 2.0, "swap": -1.2, "unsaid": -1.0,
                    "skip": -1.0, "skip_word": -0.4, "jump": -4.0, "jump_word": -0.002}


def _subs_best_path(a, b):
    """One reading of the script against the speech, start to finish: for
    each script word, the heard word the VO lines it up with (said, or said
    and misheard), or -1 when the reading goes over it. A long jump costs the
    same however far it goes, and more than a short skip, so the reading
    stays inside one column for as long as that column is what was said
    and crosses a whole column in one go, rather than hopping between two
    near-identical drafts phrase by phrase. (Alignment with two kinds of
    gap: script words down, heard words across.)"""
    n, m = len(a), len(b)
    k = SUBS_PATH_SCORES
    match, swap, unsaid = k["match"], k["swap"], k["unsaid"]
    skip, skip_word, jump, jump_word = k["skip"] + k["skip_word"], k["skip_word"], k["jump"], k["jump_word"]
    low = -1e12
    # best score ending with: both words used (M), a short skip (S), a long
    # jump (L), a heard word left over (Y); and which of those it came from
    pm = [low] * (m + 1)
    ps = [low] * (m + 1)
    pl = [low] * (m + 1)
    py = [unsaid * j for j in range(m + 1)]
    pl[0], py[0] = 0.0, low
    trail = []
    for i in range(1, n + 1):
        word = a[i - 1]
        cm = [low] * (m + 1)
        cs = [low] * (m + 1)
        cl = [low] * (m + 1)
        cy = [low] * (m + 1)
        bm = bytearray(m + 1)
        bs = bytearray(m + 1)
        bl = bytearray(m + 1)
        by = bytearray(m + 1)
        cl[0] = 0.0                       # starting anywhere in the script is free
        bl[0] = 2
        prev = b[0] if m else None
        for j in range(1, m + 1):
            # the best way to have got to (i-1, j-1), (i-1, j) and (i, j-1)
            d0, d1, d2, d3 = pm[j - 1], ps[j - 1], pl[j - 1], py[j - 1]
            best, came = d0, 0
            if d1 > best:
                best, came = d1, 1
            if d2 > best:
                best, came = d2, 2
            if d3 > best:
                best, came = d3, 3
            cm[j] = best + (match if word == b[j - 1] else swap)
            bm[j] = came
            u0, u1, u2, u3 = pm[j], ps[j], pl[j], py[j]
            # short skip: opened from a used word or a leftover heard word
            best, came = u0 + skip, 0
            if u1 + skip_word > best:
                best, came = u1 + skip_word, 1
            if u3 + skip > best:
                best, came = u3 + skip, 3
            cs[j], bs[j] = best, came
            # long jump
            best, came = u0 + jump, 0
            if u2 + jump_word > best:
                best, came = u2 + jump_word, 2
            if u3 + jump > best:
                best, came = u3 + jump, 3
            cl[j], bl[j] = best, came
            # heard word with no script word
            l0, l1, l2, l3 = cm[j - 1], cs[j - 1], cl[j - 1], cy[j - 1]
            best, came = l0, 0
            if l1 > best:
                best, came = l1, 1
            if l2 > best:
                best, came = l2, 2
            if l3 > best:
                best, came = l3, 3
            cy[j], by[j] = best + unsaid, came
        pm, ps, pl, py = cm, cs, cl, cy
        trail.append((bm, bs, bl, by))
    used = [-1] * n
    state = max(((pm[m], 0), (ps[m], 1), (pl[m], 2), (py[m], 3)))[1]
    i, j = n, m
    while i > 0:
        came = trail[i - 1][state][j]
        if state == 0:
            used[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif state == 3:
            if j == 0:
                break
            j -= 1
        else:
            i -= 1
        state = came
    return used


def _subs_drop_furniture(lines, heard_words):
    """(lines, lines taken out). A line that turns up three times or more,
    word for word, and that nobody said, is page furniture: the column
    headers a table repeats on every page, a running title, "VO:". It can
    land in the middle of a sentence when a table cell runs over a page."""
    said = {(heard_words[n]["norm"], heard_words[n + 1]["norm"]) for n in range(len(heard_words) - 1)}
    vocab = {h["norm"] for h in heard_words}
    seen = {}
    for line in lines:
        seen[line] = seen.get(line, 0) + 1
    kept, aside = [], []
    for line in lines:
        norms = [n for n in (_subs_norm(t) for t in line.split()) if n]
        heard = any(pair in said for pair in zip(norms, norms[1:])) or (len(norms) == 1 and norms[0] in vocab)
        (aside if seen[line] >= 3 and not heard else kept).append(line)
    return kept, aside


def _subs_one_version(lines, heard_words):
    """(lines, text taken out). Some scripts carry the VO text more than
    once: an earlier draft of the translation beside the final one, a
    description that repeats the intro, notes that quote the lines they
    changed. All of it "was heard", so none of it is caught as a foreign
    column, and timing it gives doubled words and captions that flash by.
    When the script holds clearly more sayable text than the VO has words,
    the script is read against the speech as one path (_subs_best_path).
    A stretch the path goes over is a repeat when it reads like the VO or
    like the lines the path did use, and is taken out. Text nobody said
    and that repeats nothing is left for align_script, as before."""
    said = {(heard_words[n]["norm"], heard_words[n + 1]["norm"]) for n in range(len(heard_words) - 1)}
    flat = []                              # (line, position in line, norm)
    for li, line in enumerate(lines):
        for k, tok in enumerate(line.split()):
            nrm = _subs_norm(tok)
            if nrm:
                flat.append((li, k, nrm))

    def neighbours(pairs, reach=1):
        """Which words sit beside a same-line neighbour (or one word along,
        with reach 2) in a way `pairs` has."""
        out = [False] * len(flat)
        for step in range(1, reach + 1):
            for x in range(len(flat) - step):
                if flat[x][0] == flat[x + step][0] and (flat[x][2], flat[x + step][2]) in pairs:
                    out[x] = out[x + step] = True
        return out

    n_heard = len(heard_words)
    if n_heard < 20 or sum(neighbours(said)) <= 1.25 * n_heard or len(flat) * n_heard > SUBS_PATH_CELLS:
        return lines, []
    pairs = _subs_best_path([f[2] for f in flat], [h["norm"] for h in heard_words])
    used = [j >= 0 for j in pairs]
    # what the path's own text says, pair by pair (line ends and the odd
    # misheard word in between don't break a pair)
    said_words = [flat[x][2] for x in range(len(flat)) if used[x]]
    on_path = set(zip(said_words, said_words[1:]))
    like = neighbours(said | on_path, reach=2)
    # where on the path each pair of words sits (first word's place in flat)
    said_at = [x for x in range(len(flat)) if used[x]]
    where = {}
    for x, y in zip(said_at, said_at[1:]):
        where.setdefault((flat[x][2], flat[y][2]), []).append(x)
    gone = set()                           # places in flat to take out
    repeats = []                           # (start, end, ends where the path picks up again, twins on the path)
    i = 0
    while i < len(flat):
        if used[i]:
            i += 1
            continue
        j = i
        while j < len(flat) and not used[j]:
            j += 1
        # the stretch i..j, a line (or the part of a line inside it) at a time
        parts, s = [], i
        while s < j:
            e = s
            while e < j and flat[e][0] == flat[s][0]:
                e += 1
            parts.append([s, e, e - s >= 3 and sum(like[s:e]) >= max(2, 0.5 * (e - s))])
            s = e
        # a word or two left over between repeats, or at their tail, goes too
        for n, part in enumerate(parts):
            if not part[2] and part[1] - part[0] <= 2 and j - i >= 6:
                before = parts[n - 1][2] if n else False
                after = parts[n + 1][2] if n + 1 < len(parts) else False
                if before and (after or n + 1 == len(parts) or sum(like[part[0]:part[1]]) > 0):
                    part[2] = True
        for s, e, rival in parts:
            if rival:
                gone.update(range(s, e))
                twins = [min(where[pair], key=lambda y: abs(y - x))
                         for x in range(s, e - 1) for pair in [(flat[x][2], flat[x + 1][2])] if pair in where]
                repeats.append((s, e, e == j and j < len(flat), twins))
        i = j
    # Which copy does the VO use: the later one (the final draft sits after
    # the earlier draft) or the earlier one? Whichever most repeats say.
    later = sum(1 if y > s else -1 for s, _e, _r, twins in repeats for y in twins)
    for s, e, resumes, twins in repeats:
        # A table cell that runs over a page puts the tail of the OTHER
        # draft straight after this page's part of the voiced one, and the
        # path can run on into it for a line before it finds its way back.
        # Then the words set aside here are the voiced draft's, and their
        # twin on the path is the stray: swap them over.
        against = [y for y in twins if (y > s) != (later > 0)]
        if not resumes or later == 0 or len(against) < 2 or len(against) < len(twins) - len(against):
            continue
        a = min(against)
        while a > 0 and flat[a - 1][0] == flat[a][0]:
            a -= 1                                     # back to the start of that line
        z = max(against) + 1
        while z < len(flat) and used[z]:
            z += 1                                     # on to where the path leaves it
        if a < s < z or a < e <= z or sum(1 for x in range(a, z) if used[x]) > 12:
            continue
        if later > 0 and z <= s:
            gone.update(range(a, s))                   # the stray, and the rest of its draft
            gone.difference_update(range(s, e))
    gone = {(flat[x][0], flat[x][1]) for x in gone}
    if not gone:
        return lines, []
    kept, aside = [], []
    for li, line in enumerate(lines):
        toks = line.split()
        out = [k for k in range(len(toks)) if (li, k) in gone]
        if not out:
            kept.append(line)
            continue
        # punctuation, arrows and dashes go with the words around them
        rest = [k for k in range(len(toks)) if (li, k) not in gone and _subs_norm(toks[k])]
        aside.append(" ".join(toks[k] for k in out) if rest else line)
        if rest:
            kept.append(" ".join(toks[k] for k in range(rest[0], rest[-1] + 1) if (li, k) not in gone))
    return kept, aside


def _subs_heard_words(heard):
    """Resolve's captions [(start_s, end_s, text)] -> one entry per word,
    its time shared out along the caption by length."""
    out = []
    for start, end, text in sorted(heard):
        toks = [(t, _subs_norm(t)) for t in (text or "").split()]
        toks = [(t, n) for t, n in toks if n]
        total = sum(len(n) for _t, n in toks)
        if not toks or end <= start:
            continue
        at = start
        for _t, n in toks:
            span = (end - start) * len(n) / total
            out.append({"norm": n, "start": at, "end": at + span})
            at += span
    return out


def _subs_blocks(a, b):
    """Matching runs between script and heard words. A run of 3+ words is
    trusted. Shorter runs only count when they sit close to a trusted run
    on both sides -- a stray 'the' in a title must not anchor a caption."""
    raw = [m for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if m.size]
    strong = [m for m in raw if m.size >= 3]
    if not strong:
        return [m for m in raw if m.size >= 2]
    keep = []
    for m in raw:
        if m.size >= 3:
            keep.append(m)
            continue
        near = min(max(abs(m.a - (s.a + s.size)), abs(m.b - (s.b + s.size))) if m.a >= s.a
                   else max(abs(s.a - (m.a + m.size)), abs(s.b - (m.b + m.size))) for s in strong)
        if near <= 8:
            keep.append(m)
    # A single small word ("de", "the", "a") matched on its own only counts
    # when it sits the same number of words from its neighbours in the script
    # as in the speech. Otherwise it is some other "de", and pinning a
    # caption to it drags the words before it late.
    out = []
    for n, m in enumerate(keep):
        if m.size == 1 and (len(a[m.a]) <= 3 or a[m.a] in SUBS_WEAK_WORDS):
            before = out[-1] if out else None
            after = keep[n + 1] if n + 1 < len(keep) else None
            gap_before = (m.a - (before.a + before.size), m.b - (before.b + before.size)) if before else (m.a, m.b)
            gap_after = (after.a - m.a - 1, after.b - m.b - 1) if after else (len(a) - m.a - 1, len(b) - m.b - 1)
            if gap_before[0] != gap_before[1] and gap_after[0] != gap_after[1]:
                continue
        out.append(m)
    return out


def _subs_line_spans(words, i1, i2):
    """Split script words i1..i2 into (start, end, covers_whole_line)."""
    spans, i = [], i1
    while i < i2:
        j = i
        while j < i2 and words[j]["line"] == words[i]["line"]:
            j += 1
        whole = (i == 0 or words[i - 1]["line"] != words[i]["line"]) and \
                (j == len(words) or words[j]["line"] != words[i]["line"])
        spans.append((i, j, whole))
        i = j
    return spans


def align_script(words, heard_words):
    """Give each spoken script word a start/end time. Returns (timed words,
    skipped lines, heard-word index ranges that aren't in the script)."""
    a = [w["norm"] for w in words]
    b = [h["norm"] for h in heard_words]
    blocks = _subs_blocks(a, b)
    timed, skipped, unscripted = [], [], []

    def place(i1, i2, j1, j2):
        """Script words i1..i2 were said somewhere in heard words j1..j2."""
        if i1 == i2:
            if j2 > j1:
                unscripted.append((j1, j2))
            return
        # The last word or two of a sentence the VO was in the middle of
        # ("... another fun and unusual / photo / stop.") belong to it even
        # when the transcriber lost them and the PDF put them on lines of
        # their own. A heading never finishes somebody else's sentence.
        tail = i1
        if i1 > 0 and not words[i1 - 1]["sent"]:
            for e in range(i1 + 1, min(i2, i1 + 3) + 1):
                if words[e - 1]["sent"]:
                    tail = e
                    break
        # ... but only if there is a hole in the speech for them. When the VO
        # runs straight on ("... em direção ao | Central Waterfront") the odd
        # words in between are the other language's column, carried over a
        # page break, and nobody said them.
        if tail > i1 and j1 == j2 and 0 < j1 < len(heard_words):
            hole = heard_words[j1]["start"] - heard_words[j1 - 1]["end"]
            if hole < max(0.3, 0.2 * (tail - i1)):
                tail = i1
        spans = _subs_line_spans(words, tail, i2) if j1 == j2 else _subs_line_spans(words, i1, i2)
        if j1 == j2:
            # nothing heard here. Whole lines are headings / notes, not VO.
            # A word or two inside a spoken line is the transcriber's miss.
            t = heard_words[j1 - 1]["end"] if j1 > 0 else (heard_words[0]["start"] if heard_words else 0.0)
            for w in words[i1:tail]:
                timed.append(dict(w, start=t, end=t, guess=True))
            for s, e, whole in spans:
                # A transcriber drops little words ("a", "the", "de"), never a
                # "Fremont" or a "buildings": those are a heading stuck to the
                # line, or the tail of the other language's column.
                little = all(len(w["norm"]) <= 4 for w in words[s:e])
                opens_line = s == 0 or words[s - 1]["line"] != words[s]["line"]
                heading = opens_line and e - s >= 2 and all(
                    w["text"][:1].isupper() and not w["sent"] and not w["clause"] for w in words[s:e])
                if whole or e - s > 3 or not little or heading:
                    skipped.append(" ".join(w["text"] for w in words[s:e]))
                else:
                    for w in words[s:e]:
                        timed.append(dict(w, start=t, end=t, guess=True))
            return
        # More script here than speech: the surplus is headings and notes.
        # Drop whole lines that sound least like what was heard until the
        # script no longer outruns the speech.
        heard_set = b[j1:j2]

        def alike(norm):
            return any(norm == h or SequenceMatcher(None, norm, h).ratio() >= 0.8 for h in heard_set)

        def likeness(s, e):
            return sum(1 for w in words[s:e] if alike(w["norm"])) / (e - s)

        surplus = (i2 - i1) - (j2 - j1)
        dropped = set()
        for s, e, whole in sorted((sp for sp in spans if sp[2]), key=lambda sp: likeness(sp[0], sp[1])):
            # "SEGMENT 3, Centrum", "INTRO": a label in capitals that sounds
            # like nothing that was said goes whatever the word count says
            label = words[s]["text"].strip("\"'“‘(")[:4].isupper() and likeness(s, e) == 0 and not any(
                w["text"].lstrip("\"'“‘(")[:1].islower() or w["sent"] for w in words[s:e])
            if label and s >= tail:
                dropped.add(s)
                surplus -= e - s
                skipped.append(" ".join(w["text"] for w in words[s:e]))
                continue
            nothing_like_it = e - s >= 4 and likeness(s, e) == 0
            if (surplus < (e - s) and not nothing_like_it) or likeness(s, e) >= 0.5 or s < tail:
                continue
            dropped.add(s)
            surplus -= e - s
            skipped.append(" ".join(w["text"] for w in words[s:e]))
        keep = [k for s, e, _w in spans if s not in dropped for k in range(s, e)]
        # Still far more script than speech, with no whole line to blame:
        # the script has something else sharing these lines (a second
        # language set beside the first). Keep the words that sit against
        # the matched text on their own line, or sound like what was heard.
        room = (j2 - j1) + 2
        if len(keep) > room + 3:
            left_line = words[i1 - 1]["line"] if i1 > 0 else None
            right_line = words[i2]["line"] if i2 < len(words) else None
            chosen = {k for k in keep if alike(words[k]["norm"])}
            head = [k for k in keep if words[k]["line"] == left_line]
            tail = [k for k in reversed(keep) if words[k]["line"] == right_line]
            turn = 0
            while len(chosen) < room and (head or tail):
                side = head if (turn % 2 == 0 and head) or not tail else tail
                chosen.add(side.pop(0))
                turn += 1
            if chosen:
                gone = [k for k in keep if k not in chosen]
                skipped.append(" ".join(words[k]["text"] for k in gone))
                keep = [k for k in keep if k in chosen]
        if not keep:
            unscripted.append((j1, j2))
            return
        hs = heard_words[j1:j2]
        if len(keep) == len(hs):
            for k, h in zip(keep, hs):                 # word for word
                timed.append(dict(words[k], start=h["start"], end=h["end"]))
            return
        # Otherwise share the speech out by length. A sentence end in the
        # script is pinned to a pause in the speech when they pair up, so
        # the first word after a pause never starts before it.
        s_cuts = [n + 1 for n, k in enumerate(keep[:-1]) if words[k]["sent"]]
        h_cuts = [n + 1 for n in range(len(hs) - 1) if hs[n + 1]["start"] - hs[n]["end"] >= 0.5]
        if not s_cuts or len(s_cuts) != len(h_cuts):
            s_cuts, h_cuts = [], []
        for (sa, sb), (ha, hb) in zip(zip([0] + s_cuts, s_cuts + [len(keep)]), zip([0] + h_cuts, h_cuts + [len(hs)])):
            part, speech = keep[sa:sb], hs[ha:hb]
            lengths = [h["end"] - h["start"] for h in speech]
            total_t = sum(lengths) or 1e-6
            total_c = sum(len(words[k]["norm"]) for k in part)

            def when(share, opening):
                left = share * total_t
                for h, d in zip(speech, lengths):
                    if left < d - 1e-9 or (not opening and left <= d + 1e-9):
                        return h["start"] + min(left, d)
                    left -= d
                return speech[-1]["end"]

            done = 0
            for k in part:
                start = when(done / total_c, True)
                done += len(words[k]["norm"])
                timed.append(dict(words[k], start=start, end=max(start, when(done / total_c, False))))

    pi = pj = 0
    for m in blocks:
        place(pi, m.a, pj, m.b)
        for k in range(m.size):
            h = heard_words[m.b + k]
            timed.append(dict(words[m.a + k], start=h["start"], end=h["end"]))
        pi, pj = m.a + m.size, m.b + m.size
    place(pi, len(words), pj, len(heard_words))

    # A full stop the VO read straight through, with a small letter after it
    # on the next line of the script, wasn't a sentence end.
    for n, w in enumerate(timed[:-1]):
        nxt = timed[n + 1]
        if w["sent"] and nxt["line"] != w["line"] and w["text"].rstrip("\"'”’)]").endswith(".") \
                and nxt["text"].lstrip("\"'“‘([")[:1].islower() and nxt["start"] - w["end"] < 0.25:
            w["sent"] = False
    # A word the transcriber missed has no time of its own. It sits against
    # the word before it, unless that word ended a sentence (or there is
    # none): then it opens the next sentence and sits against the word after.
    for n, w in enumerate(timed):
        if not w.get("guess"):
            continue
        before = timed[n - 1] if n else None
        after = next((x for x in timed[n + 1:] if not x.get("guess")), None)
        if before is not None and not before["sent"]:
            w["start"] = w["end"] = before["end"]
        elif after is not None:
            w["start"] = w["end"] = after["start"]
        elif before is not None:
            w["start"] = w["end"] = before["end"]
    return timed, skipped, unscripted


# ------------------------------------------------------------- caption layout
def _subs_len(tokens):
    return sum(len(t) for t in tokens) + max(0, len(tokens) - 1)


def _subs_splits_name(last, nxt):
    """True when a break between these two words cuts a name in half."""
    return (last[:1].isupper() and nxt[:1].isupper() and last[-1:].isalnum()
            and last.lower() not in SUBS_WEAK_WORDS)


def _subs_shape(state):
    """(single, two) for the dialog's "Caption lines" choice. single: the
    longest a one-line caption may be (None = the longest-line setting).
    two: whether a caption may wrap onto a second line."""
    choice = int((state or {}).get("shape", 0) or 0)
    if choice == 1:
        return SUBS_SINGLE_CHARS, False
    if choice == 2:
        return SUBS_SINGLE_CHARS, True
    return None, True


def _subs_layout(tokens, width, single=None, two=True):
    """(lines, flaw). One line when it fits (within `single` characters
    when that is set, else within `width`). Otherwise two, bottom-heavy:
    the top line is only ever the longer one when it ends on a comma (or
    other punctuation), because breaking where the VO breathes reads
    better than an even split. flaw is above zero when the only break on
    offer strands a "the" / "of" or cuts a name in half, so the caption
    builder can try a different caption instead. Returns (None, 0) when
    the words can't be laid out at this width, or need a second line
    when `two` is off."""
    if _subs_len(tokens) <= (single or width):
        return [" ".join(tokens)], 0.0
    if not two:
        return None, 0.0
    best = None
    for k in range(1, len(tokens)):
        top, bottom = _subs_len(tokens[:k]), _subs_len(tokens[k:])
        if top > width or bottom > width:
            continue
        last, flaw = tokens[k - 1], 0.0
        at_comma = last.rstrip("\"'”’").endswith((",", ";", ":", ".", "!", "?", "—", "–"))
        if top > bottom and not at_comma:
            continue                       # bottom-heavy, unless the break is at a comma
        if _fold_accents(last.lower().strip("\"'“‘(")) in SUBS_WEAK_WORDS:
            flaw = 6.0                     # don't strand "the" / "of" / "à" at a line end
        elif _subs_splits_name(last, tokens[k]):
            flaw = 12.0                    # keep "Chao Phraya" on one line
        cost = abs(bottom - top) * 0.5 + flaw * 2   # a clean break beats an even one
        if at_comma:
            cost -= 8                      # breaking after punctuation reads best
        if best is None or cost < best[0]:
            best = (cost, k, flaw)
    if best is None:
        return None, 0.0
    k = best[1]
    return [" ".join(tokens[:k]), " ".join(tokens[k:])], best[2]


def split_two_lines(tokens, width, single=None, two=True):
    return _subs_layout(tokens, width, single, two)[0]


def build_captions(timed, width, fps, single=None, two=True):
    """Group timed words into captions of up to two lines (one line only
    when `two` is off). Breaks at pauses and sentence ends first, then
    commas, never mid-phrase if it can help it. Returns
    [{start, end, lines}] in seconds."""
    one = single or width
    reach = max(one, 2 * width + 1) if two else one   # the most text a caption can hold
    full = width if two else one                      # what counts as a well-filled line
    # 1. hard breaks: a sentence end or a pause in the VO always ends a caption
    runs, cur = [], []
    for idx, w in enumerate(timed):
        cur.append(w)
        nxt = timed[idx + 1] if idx + 1 < len(timed) else None
        if nxt is None or w["sent"] or nxt["start"] - w["end"] >= SUBS_PAUSE_SECONDS:
            runs.append(cur)
            cur = []

    # 2. inside a run, pick the cuts. A caption should end where the VO
    #    takes a breath: after a comma if there is one in reach. A cut in
    #    the middle of a phrase costs more, most of all after "the" / "of"
    #    or through the middle of a name, and stubs of a word or two are
    #    avoided.
    def cost(ws, nxt):
        text = [w["text"] for w in ws]
        lines, flaw = _subs_layout(text, width, single, two)
        if lines is None:
            return None if len(ws) > 1 else 10.0      # one over-long word stands alone
        k = SUBS_COST
        c = k["caption"] + flaw
        if nxt is not None and not ws[-1]["clause"]:
            c += k["mid_phrase"]
            if ws[-1]["norm"] in SUBS_WEAK_WORDS:
                c += k["weak_end"]
            elif _subs_splits_name(ws[-1]["text"], nxt["text"]):
                c += k["name_split"]
            elif nxt["norm"] in SUBS_JOINERS:
                c -= k["before_joiner"]    # "... / and the best place" reads fine
        if len(ws) > 2:
            # a word or two left hanging on the wrong side of a comma:
            # "bowls; it's said to ..." or "... River, where longtail"
            if ws[0]["clause"]:
                c += k["fragment"]
            if nxt is not None and not ws[-1]["clause"] and (ws[-2]["clause"] or ws[-3]["clause"]):
                c += k["fragment"]
        size = _subs_len(text)
        if size < k["stub_size"] * full:
            c += k["stub"] * (1 - size / (k["stub_size"] * full))
        spoken = ws[-1]["end"] - ws[0]["start"]
        if spoken < k["flash_seconds"]:    # gone before anyone can read it
            c += k["flash"] * (1 - spoken / k["flash_seconds"])
        return c

    groups = []
    for run in runs:
        n = len(run)
        best = [0.0] + [None] * n
        back = [0] * (n + 1)
        for i in range(1, n + 1):
            for j in range(i - 1, -1, -1):
                if best[j] is None:
                    continue
                if _subs_len([w["text"] for w in run[j:i]]) > reach:
                    break
                c = cost(run[j:i], run[i] if i < n else None)
                if c is not None and (best[i] is None or best[j] + c < best[i]):
                    best[i], back[i] = best[j] + c, j
        cuts, i = [], n
        while i > 0:
            cuts.append((back[i], i))
            i = back[i]
        groups.extend(run[a:z] for a, z in reversed(cuts))

    frame = 1.0 / fps
    caps = []
    for g in groups:
        lines = (split_two_lines([w["text"] for w in g], width, single, two)
                 or [" ".join(w["text"] for w in g)])
        caps.append({"start": g[0]["start"], "end": g[-1]["end"], "lines": lines})
    # Starts first, on whole frames, so "one second" and "until the next
    # caption" below are exact to the frame.
    for c in caps:
        c["start"] = round(c["start"] * fps) / fps
    for n, c in enumerate(caps):
        limit = caps[n + 1]["start"] - SUBS_GAP_FRAMES * frame if n + 1 < len(caps) else None
        # Every caption holds for one second after its last word, then goes.
        # If the next caption starts inside that second it takes over at its
        # own start: a hold never runs over, or delays, the caption after it.
        spoken = round(c["end"] * fps) / fps
        c["end"] = max(spoken + SUBS_HOLD_SECONDS, c["start"] + SUBS_MIN_SECONDS)
        if limit is not None and c["end"] > limit:
            c["end"] = limit
        c["end"] = max(round(c["end"] * fps) / fps, c["start"] + frame)
    return caps


def _subs_stamp(seconds):
    ms = int(round(max(0.0, seconds) * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def captions_to_srt(caps, offset=0.0):
    """offset: seconds added to every time, so the file can carry the
    timeline's own timecode (01:00:00 start) the way Resolve's export does."""
    out = []
    for n, c in enumerate(caps, 1):
        out.append(f"{n}\n{_subs_stamp(c['start'] + offset)} --> {_subs_stamp(c['end'] + offset)}\n"
                   + "\n".join(c["lines"]) + "\n")
    return "\n".join(out)


def script_to_captions(lines, heard, width, fps, single=None, two=True):
    """Everything between 'script text + what Resolve heard' and captions."""
    heard_words = _subs_heard_words(heard)
    lines, furniture = _subs_drop_furniture(lines, heard_words)
    lines, aside, parted = _subs_spoken_lines(lines, heard_words)
    lines, rivals = _subs_one_version(lines, heard_words)
    words = _subs_script_words(lines)
    timed, skipped, ranges = align_script(words, heard_words)
    caps = build_captions(timed, width, fps, single, two)
    # VO nobody wrote down: three or more words in a row with no script
    holes = [(heard_words[j1]["start"], heard_words[j2 - 1]["end"],
              " ".join(h["norm"] for h in heard_words[j1:j2]))
             for j1, j2 in ranges if j2 - j1 >= 3]
    return caps, {"script_words": len(words), "heard_words": len(heard_words),
                  "used_words": len(timed), "skipped": furniture + aside + rivals + skipped,
                  "unscripted": sum(j2 - j1 for j1, j2 in ranges), "holes": holes,
                  # two languages sharing most lines: the PDF read straight across
                  "two_up": parted >= 5 and parted >= 0.25 * len(lines),
                  # the VO text is in the script more than once (drafts side by side)
                  "versions": len(rivals),
                  "matched": min(len(heard_words), sum(1 for w in timed if not w.get("guess")))}


# -------------------------------------------------------------------- Resolve
def timeline_timing(timeline):
    """How this timeline counts time, checked per timeline because old
    projects differ: {"fps": the real rate (29.97 is 30000/1001), "label":
    "29.97", "drop": True / False / None if Resolve won't say, "start":
    the start timecode as text}. Drop-frame only changes how frames are
    labelled, never how long they last, so caption times always come from
    frames / real rate; what it does change is where the hour lands,
    which timeline_start_seconds() reads off the start timecode."""
    label = str(timeline.GetSetting("timelineFrameRate") or "29.97").strip()
    try:
        fps = float(label.split()[0])
    except Exception:
        fps, label = 29.97, "29.97"
    nominal = round(fps)
    if abs(fps - nominal) > 0.005 and abs(fps - nominal * 1000 / 1001) < 0.02:
        fps = nominal * 1000 / 1001.0        # 23.976, 29.97, 59.94, 119.88
    start = ""
    try:
        start = str(timeline.GetStartTimecode() or "").strip()
    except Exception:
        pass
    drop = None
    try:
        flag = str(timeline.GetSetting("timelineDropFrameTimecode")).strip().lower()
        if flag in ("1", "true"):
            drop = True
        elif flag in ("0", "false"):
            drop = False
    except Exception:
        pass
    if drop is None and start:
        drop = ";" in start                  # Resolve writes drop-frame as 01:00:00;00
    return {"fps": fps, "label": label, "drop": drop, "start": start}


def _subs_track_items(timeline):
    out = {}
    for i in range(1, int(timeline.GetTrackCount("subtitle") or 0) + 1):
        out[i] = list(timeline.GetItemListInTrack("subtitle", i) or [])
    return out


def _subs_item_key(item):
    try:
        return (int(item.GetStart()), int(item.GetEnd()), item.GetName() or "")
    except Exception:
        return None


SUBS_LISTEN_NOTES = []      # what happened on the last listen, for the report
SUBS_TRACK_NAME = "Script to Subtitles"      # what the tool calls the subtitle track it fills
SUBS_WORK_NAME = "Script to Subtitles (working)"


def _subs_settled(timeline, sleep):
    """The subtitle tracks, read until two reads in a row agree. Straight
    after a timeline is opened Resolve can still be filling them in."""
    def sig(tracks):
        return [(i, len(its), _subs_item_key(its[0]) if its else None) for i, its in sorted(tracks.items())]
    last = _subs_track_items(timeline)
    for _try in range(6):
        sleep(0.4)
        now = _subs_track_items(timeline)
        if sig(now) == sig(last):
            return now
        last = now
    return last


def subtitle_tracks_brief(timeline):
    """'ST1 "Subtitle" 54, ST2 "Script to Subtitles 13:40" 58' for the report."""
    parts = []
    try:
        for i, items in sorted(_subs_track_items(timeline).items()):
            try:
                name = timeline.GetTrackName("subtitle", i) or ""
            except Exception:
                name = ""
            parts.append(f"ST{i} \"{name}\" {len(items)}")
    except Exception:
        return "couldn't be read"
    return ", ".join(parts) or "none"


def _subs_protect(timeline, tracks):
    """Lock every subtitle track that already holds captions, so nothing
    Resolve or this tool does next can write over them. Returns what was
    locked, as the first caption of each (track numbers can shift)."""
    held = []
    for i, items in sorted(tracks.items()):
        if not items:
            continue
        try:
            if not timeline.GetIsTrackLocked("subtitle", i) and timeline.SetTrackLock("subtitle", i, True):
                held.append(_subs_item_key(items[0]))
        except Exception:
            pass
    return held


def _subs_release(timeline, held):
    if not held:
        return
    try:
        for i, items in sorted(_subs_track_items(timeline).items()):
            if items and _subs_item_key(items[0]) in held:
                timeline.SetTrackLock("subtitle", i, False)
    except Exception:
        pass
    del held[:]


def _subs_transcribe(timeline, language_attr, sleep):
    """One 'Create Subtitles from Audio' pass with the audio as it is now.
    Returns ([(start_s, end_s, text)] or None if Resolve refused, note)."""
    fps = timeline_timing(timeline)["fps"]
    before = _subs_settled(timeline, sleep)
    seen = {_subs_item_key(it) for items in before.values() for it in items}
    settings = {
        resolve.SUBTITLE_LANGUAGE: getattr(resolve, language_attr, resolve.AUTO_CAPTION_AUTO),
        resolve.SUBTITLE_CHARS_PER_LINE: SUBS_LISTEN_CHARS,
        resolve.SUBTITLE_LINE_BREAK: resolve.AUTO_CAPTION_LINE_SINGLE,
        resolve.SUBTITLE_GAP: 0,
    }
    heard, junk, chosen, after = [], [], None, before
    began = _time.time()
    try:
        if not timeline.CreateSubtitlesFromAudio(settings):
            return None, f"Resolve said no after {_time.time() - began:.0f}s"
        took = _time.time() - began
        # Resolve normally does the whole job inside that call. If it came
        # back at once it may still be working, so give it longer to show
        # something -- but never the 20 minutes a silent failure used to cost.
        grace = SUBS_GRACE_SLOW if took < 3 else SUBS_GRACE_QUICK
        waited, last, stable, fresh = 0.0, -1, 0, []
        while waited < SUBS_TRANSCRIBE_TIMEOUT:
            after = _subs_track_items(timeline)
            fresh = [(i, it) for i, items in after.items() for it in items if _subs_item_key(it) not in seen]
            if not fresh and waited >= grace:
                break
            if fresh and len(fresh) == last:
                stable += 1
                if stable >= 2:
                    break
            else:
                stable = 0
            last = len(fresh)
            sleep(1.0)
            waited += 1.0
        # Which of the new captions are Resolve's working ones? They sit on
        # one track and are short single lines (that is what was asked for).
        # Anything else that looks new is an older caption Resolve nudged
        # or cut into while it worked, and is not something it heard.
        by_track = {}
        for i, item in fresh:
            by_track.setdefault(i, []).append(item)

        def working(item):
            text = (item.GetName() or "").strip()
            return "\n" not in text and len(text) <= SUBS_LISTEN_CHARS + 12

        rawish = [i for i, its in by_track.items() if sum(1 for it in its if working(it)) >= 0.8 * len(its)]
        new_ones = [i for i in rawish if i not in before or not before[i]]
        if by_track:
            chosen = max(new_ones or rawish or by_track)
            junk = by_track[chosen]
        start = int(timeline.GetStartFrame())
        # Everything on that track counts, not only what looks new: a working
        # caption can match an older one to the frame and the letter.
        for item in (after.get(chosen, []) if chosen is not None else []):
            text = (item.GetName() or "").replace("\n", " ").strip()
            a, z = (int(item.GetStart()) - start) / fps, (int(item.GetEnd()) - start) / fps
            # a long line squeezed into a few frames is the stub of an older
            # caption, not speech
            if text and z > a and len(text) / (z - a) <= 40 and working(item):
                heard.append((a, z, text))
        heard.sort()
        if chosen is not None:
            try:
                timeline.SetTrackName("subtitle", chosen, SUBS_WORK_NAME)
            except Exception:
                pass
        note = (f"Resolve took {took:.0f}s and made {len(heard)} caption(s) on ST{chosen}"
                if chosen is not None else f"Resolve took {took:.0f}s and made no captions")
        note += f"; subtitle tracks {len(before)} -> {len(after)}"
        if len(by_track) > 1:
            note += f" (other tracks changed too: {', '.join(f'ST{i}' for i in sorted(by_track) if i != chosen)})"
        return heard, note
    finally:
        # Take Resolve's working captions away again: the whole track when it
        # is new and holds nothing else, otherwise just those captions.
        # Nothing on any other track is touched.
        try:
            if chosen is not None:
                on_it = after.get(chosen, [])
                mostly_working = sum(1 for it in on_it if "\n" not in (it.GetName() or "").strip()
                                     and len((it.GetName() or "").strip()) <= SUBS_LISTEN_CHARS + 12) >= 0.8 * max(1, len(on_it))
                if len(after) > len(before) and mostly_working:
                    timeline.DeleteTrack("subtitle", chosen)
                else:
                    timeline.DeleteClips(junk, False)
        except Exception:
            log("  Couldn't remove Resolve's temporary subtitle track -- delete it by hand.")


def listen_to_track(timeline, track_index, language_attr, sleep=None):
    """Have Resolve transcribe the VO and hand back [(start_s, end_s, text)]
    measured from the start of the timeline, or None if Resolve refused.
    Subtitle tracks that already hold captions are locked first so Resolve
    has to work on a track of its own. It listens with only the VO track
    switched on; if that comes back empty, once more with the audio as the
    editor left it; and if the locks were the problem, once more without
    them. Audio tracks and locks are always put back."""
    sleep = sleep or _time.sleep
    del SUBS_LISTEN_NOTES[:]
    n_audio = int(timeline.GetTrackCount("audio") or 0)
    original = {i: bool(timeline.GetIsTrackEnabled("audio", i)) for i in range(1, n_audio + 1)}
    label = f"A{track_index}"
    held = _subs_protect(timeline, _subs_settled(timeline, sleep))

    def solo(on):
        for i in range(1, n_audio + 1):
            timeline.SetTrackEnable("audio", i, (i == track_index) if on else original[i])

    try:
        solo(True)
        heard, note = _subs_transcribe(timeline, language_attr, sleep)
        SUBS_LISTEN_NOTES.append(f"{label} on its own: {note}")
        if heard:
            return heard
        if heard is not None:
            solo(False)
            heard, note = _subs_transcribe(timeline, language_attr, sleep)
            SUBS_LISTEN_NOTES.append(f"whole timeline as it plays: {note}")
            if heard:
                SUBS_LISTEN_NOTES.append("mix")
                return heard
        if held:
            _subs_release(timeline, held)
            solo(True)
            heard, note = _subs_transcribe(timeline, language_attr, sleep)
            SUBS_LISTEN_NOTES.append(f"{label} again, with the existing subtitle tracks unlocked: {note}")
        return heard
    finally:
        for i, state in original.items():
            try:
                timeline.SetTrackEnable("audio", i, state)
            except Exception:
                pass
        _subs_release(timeline, held)


def open_timeline(project, timeline, sleep=None):
    """Make this the timeline Resolve is showing, on the Edit page, and
    hand back Resolve's own handle to it. None if it won't switch."""
    sleep = sleep or _time.sleep
    try:
        if (resolve.GetCurrentPage() or "").lower() not in ("edit", "cut"):
            resolve.OpenPage("edit")
    except Exception:
        pass
    want = timeline.GetName()
    try:
        wanted_id = timeline.GetUniqueId()
    except Exception:
        wanted_id = None
    project.SetCurrentTimeline(timeline)
    get_current = getattr(project, "GetCurrentTimeline", None)
    if get_current is None:
        return timeline
    for _try in range(10):
        current = get_current()
        try:
            same = current is not None and (current.GetUniqueId() == wanted_id if wanted_id else current.GetName() == want)
        except Exception:
            same = current is not None and current.GetName() == want
        if same:
            sleep(1.0)                     # let the page finish loading it
            return current
        sleep(0.5)
        project.SetCurrentTimeline(timeline)
    return None


SUBS_PLACE_NOTES = []       # what happened on the last placement, for the report
SUBS_PLACE_CLEARED = []     # ... and what older subtitles were cleared once the new ones were in


def clear_subtitle_tracks(timeline, keep=None):
    """Take every subtitle track off the timeline, locked or not, except
    track number `keep`. Returns (tracks removed, captions removed,
    captions that wouldn't go, where `keep` sits afterwards)."""
    tracks = _subs_track_items(timeline)
    doomed = [i for i in sorted(tracks, reverse=True) if i != keep]
    n_caps = sum(len(tracks[i]) for i in doomed)
    for i in doomed:
        try:
            timeline.SetTrackLock("subtitle", i, False)
        except Exception:
            pass
        gone = False
        try:
            gone = bool(timeline.DeleteTrack("subtitle", i))
        except Exception:
            pass
        if gone:
            if keep is not None and i < keep:
                keep -= 1
        else:                              # Resolve won't always drop a track: empty it instead
            try:
                items = list(timeline.GetItemListInTrack("subtitle", i) or [])
                if items:
                    timeline.DeleteClips(items, False)
            except Exception:
                pass
    left = sum(len(v) for i, v in _subs_track_items(timeline).items() if i != keep)
    return len(doomed), n_caps - left, left, keep


def _subs_fresh_copy(srt_path):
    """A copy of the captions under a name Resolve has never imported.
    Resolve keeps what it read the first time it imported a path, so the
    same path twice hands back the OLD captions."""
    try:
        folder = os.path.join(tempfile.gettempdir(), "infinite_forms_subtitles")
        os.makedirs(folder, exist_ok=True)
        stem = os.path.splitext(os.path.basename(srt_path))[0]
        stamp, n = _time.strftime("%Y%m%d-%H%M%S"), 1
        path = os.path.join(folder, f"{stem} {stamp}.srt")
        while os.path.exists(path):        # never a name Resolve has imported before
            n += 1
            path = os.path.join(folder, f"{stem} {stamp}-{n}.srt")
        with open(srt_path, "r", encoding="utf-8") as src, open(path, "w", encoding="utf-8") as dst:
            dst.write(src.read())
        return path
    except Exception:
        return srt_path


def _subs_file_away(media_pool, items):
    """Tidy the imported .srt into a 'Script to Subtitles' bin. Done after
    the captions are on the timeline, and never allowed to matter."""
    try:
        root = media_pool.GetRootFolder()
        bin_ = next((f for f in root.GetSubFolderList() or [] if f.GetName() == SUBS_TRACK_NAME), None)
        if bin_ is None:
            was = media_pool.GetCurrentFolder()
            bin_ = media_pool.AddSubFolder(root, SUBS_TRACK_NAME)
            if was:
                media_pool.SetCurrentFolder(was)
        if bin_:
            media_pool.MoveClips(list(items), bin_)
    except Exception:
        pass


SUBS_IMPORTED = []          # .srt clips this run imported; filed in their bin once every video is done


def subtitles_on_timeline(timeline, fps):
    """[(track number, track name, captions)] for every subtitle track that
    holds captions, the captions as build_captions() makes them (seconds
    from the timeline start), so they can be written out as an .srt."""
    out = []
    start = int(timeline.GetStartFrame())
    for i, items in sorted(_subs_track_items(timeline).items()):
        caps = []
        for it in items:
            try:
                caps.append({"start": (int(it.GetStart()) - start) / fps, "end": (int(it.GetEnd()) - start) / fps,
                             "lines": [l for l in (it.GetName() or "").split("\n") if l.strip()] or [""]})
            except Exception:
                pass
        if caps:
            try:
                name = timeline.GetTrackName("subtitle", i) or ""
            except Exception:
                name = ""
            out.append((i, name, sorted(caps, key=lambda c: c["start"])))
    return out


def subtitles_finish_run(media_pool):
    """After the last video: tidy this run's imported .srt clips into their
    bin. Left until now so nothing about the Media Pool changes between one
    video's captions being imported and being put on its timeline."""
    if SUBS_IMPORTED:
        _subs_file_away(media_pool, list(SUBS_IMPORTED))
    del SUBS_IMPORTED[:]


def place_srt_on_timeline(media_pool, timeline, srt_path, sleep=None, project=None,
                          first_frame=None, count=None, clear_first=False):
    """Import the SRT and lay it on a subtitle track from the start of the
    timeline. Returns True only when the captions really landed, in the
    right place (first_frame: where the first caption should start, in
    timeline frames).

    Resolve adds an imported .srt AFTER whatever the subtitle track already
    holds, and adds nothing while a subtitle track is locked. So nothing is
    locked here, and with clear_first every subtitle track is taken off
    before the captions go on: that is the only state they land in the
    right place from. Without clear_first the captions are still tried, and
    taken off again if they land late. Every try is checked, and what
    Resolve answered goes in the report."""
    sleep = sleep or _time.sleep
    del SUBS_PLACE_NOTES[:]
    SUBS_PLACE_CLEARED[:] = []
    try:
        if project is not None:
            current = project.GetCurrentTimeline()
            if current is None or current.GetUniqueId() != timeline.GetUniqueId():
                project.SetCurrentTimeline(timeline)      # captions go on whichever timeline is open
                sleep(1.0)
    except Exception:
        pass
    before = _subs_settled(timeline, sleep)
    for i in before:                                      # a locked subtitle track stops Resolve adding any
        try:
            timeline.SetTrackLock("subtitle", i, False)
        except Exception:
            pass
    if clear_first and before:
        try:
            n_tracks, n_caps, left, _keep = clear_subtitle_tracks(timeline)
            if n_caps or left:
                SUBS_PLACE_CLEARED.append(f"{n_caps} caption(s) on {n_tracks} subtitle track(s)"
                                          + (f"; {left} wouldn't delete" if left else ""))
        except Exception as exc:
            SUBS_PLACE_CLEARED.append(f"couldn't clear them ({exc})")
    sleep(1.0)                                            # let Resolve take the unlocking and clearing in
    before = _subs_track_items(timeline)
    old_sets = [frozenset(_subs_item_key(it) for it in its) for its in before.values() if its]
    try:
        items = media_pool.ImportMedia([_subs_fresh_copy(srt_path)]) or []
    except Exception as exc:
        SUBS_PLACE_NOTES.append(f"Resolve stopped while importing the captions ({exc})")
        return False
    if not items:
        SUBS_PLACE_NOTES.append("Resolve wouldn't import the .srt into the Media Pool")
        return False
    SUBS_IMPORTED.extend(items)
    sleep(0.5)
    start = int(timeline.GetStartFrame())
    tried, added_track, late = [], False, False

    def in_place(new):
        if first_frame is None:
            return True
        try:
            off = min(int(it.GetStart()) for it in new) - int(first_frame)
        except Exception:
            return True
        return abs(off) <= 3 and (count is None or len(new) >= 0.8 * count)

    def landed_on():
        """(track, its new captions) once a track shows captions that
        weren't there before, else (None, []). Tracks are told apart by
        what is on them, not by number: Resolve can renumber tracks."""
        for _try in range(10):
            found = []
            for i, its in sorted(_subs_track_items(timeline).items()):
                keys = frozenset(_subs_item_key(it) for it in its)
                if not its or keys in old_sets:
                    continue                              # empty, or a track from before (wherever it sits now)
                grown = max((o for o in old_sets if o < keys), key=len, default=None)
                new = [it for it in its if _subs_item_key(it) not in grown] if grown else list(its)
                found.append((i, new))
            if found:
                return next(((i, new) for i, new in found if in_place(new)), found[0])
            sleep(0.5)
        return None, []

    def answered(ret):
        """What AppendToTimeline handed back, in a few words."""
        got = [x for x in ret if x] if isinstance(ret, (list, tuple)) else ([ret] if ret else [])
        if not got:
            return [], "Resolve answered with nothing"
        text = f"Resolve answered with {len(got)} item(s)"
        try:
            kind = got[0].GetTrackTypeAndIndex()
            text += f" on {kind[0]} track {kind[1]}"
        except Exception:
            pass
        return got, text

    def at_start():
        return media_pool.AppendToTimeline([{"mediaPoolItem": items[0], "recordFrame": start}])

    def on_added_track():
        nonlocal added_track
        added_track = bool(timeline.AddTrack("subtitle"))
        sleep(0.5)
        return media_pool.AppendToTimeline([{"mediaPoolItem": items[0], "recordFrame": start,
                                             "trackIndex": int(timeline.GetTrackCount("subtitle") or 1)}])

    def plain():
        timeline.SetCurrentTimecode(timeline.GetStartTimecode())
        return media_pool.AppendToTimeline([items[0]])

    track = None
    for label, way in (("asked once", at_start), ("with a subtitle track made first", on_added_track),
                       ("as a plain append", plain)):
        try:
            got, said = answered(way())
        except Exception as exc:
            tried.append(f"{label}: stopped ({exc})")
            continue
        where, new = landed_on()
        if where is None and got:                         # Resolve says they went somewhere this can't see yet
            new, where = got, 0
        if where is None:
            tried.append(f"{label}: {said}, and nothing appeared on a subtitle track")
            continue
        if in_place(new):
            track = where
            tried.append(f"{label}: worked")
            break
        try:
            off = min(int(it.GetStart()) for it in new) - int(first_frame)
            late = late or off > 3
            tried.append(f"{label}: {said}; the captions landed {abs(off)} frames {'late' if off > 0 else 'early'}"
                         f" ({abs(off) / max(1.0, timeline_timing(timeline)['fps']):.0f}s), so they were taken off again")
            timeline.DeleteClips(new, False)
            sleep(0.5)
        except Exception:
            tried.append(f"{label}: {said}; the captions landed in the wrong place")
    if track is None:
        note = "Resolve imported the .srt but didn't put it on the timeline (" + "; ".join(tried) + ")"
        if late and not clear_first and old_sets:
            note += (". Resolve adds new captions after the ones a timeline already has, so they can only go in"
                     " the right place once the old ones are cleared: tick \"Clear any subtitles already on each"
                     " timeline\", or drag the .srt in by hand")
        SUBS_PLACE_NOTES.append(note)
        try:                                              # don't leave an empty track behind
            for i in range(int(timeline.GetTrackCount("subtitle") or 0), 0, -1):
                if int(timeline.GetTrackCount("subtitle") or 0) <= len(before):
                    break
                if not (timeline.GetItemListInTrack("subtitle", i) or []):
                    timeline.DeleteTrack("subtitle", i)
        except Exception:
            pass
        return False
    if not track:                                         # find the track the captions are on
        keys = {_subs_item_key(it) for it in new}
        track = next((i for i, its in sorted(_subs_track_items(timeline).items())
                      if its and _subs_item_key(its[0]) in keys), 0)
    # empty tracks made on the way go, and so do this tool's tracks from earlier runs
    replaced = 0
    try:
        for i in range(int(timeline.GetTrackCount("subtitle") or 0), 0, -1):
            name = timeline.GetTrackName("subtitle", i) or ""
            empty = not (timeline.GetItemListInTrack("subtitle", i) or [])
            if i != track and (name.startswith(SUBS_TRACK_NAME) or ((added_track or clear_first) and empty)) \
                    and timeline.DeleteTrack("subtitle", i):
                replaced += 0 if empty else 1
                if i < track:
                    track -= 1
    except Exception:
        pass
    try:
        if track:
            timeline.SetTrackName("subtitle", track, SUBS_TRACK_NAME + " " + _time.strftime("%H:%M"))
    except Exception:
        pass
    others = [f"ST{i}" for i, its in sorted(_subs_track_items(timeline).items()) if its and i != track]
    how = tried[-1].split(":")[0] if tried else ""
    SUBS_PLACE_NOTES.append((f"ST{track}" if track else "a subtitle track")
                            + (f" (placed {how})" if how and how != "asked once" else "")
                            + (f"; replaced {replaced} earlier {SUBS_TRACK_NAME} track(s)" if replaced else "")
                            + (f"; {', '.join(others)} already had captions and was left alone" if others else ""))
    return True


SUBS_MAX_VIDEOS = 6
SUBS_NONE = "(none)"
SUBS_LANG_FROM_NAME = "From name"
SUBS_VO_AUTO = "Auto (HUMAN VO, then any VO track)"
SUBS_SCRIPT_TYPES = (".pdf", ".docx", ".txt")
SUBS_TIMEBASES = ("Timeline timecode (starts at 01:00:00)", "Start from zero")
# How a language shows up in a timeline or script name: (Resolve's name for
# it, codes, words).
SUBS_NAME_LANGUAGES = (
    ("AUTO_CAPTION_ENGLISH", {"EN", "ENG"}, {"english", "ingles"}),
    ("AUTO_CAPTION_PORTUGUESE", {"PT", "PTBR", "BRPT", "POR", "BR"}, {"portuguese", "portugues"}),
    ("AUTO_CAPTION_SPANISH", {"ES", "ESP"}, {"spanish", "espanol"}),
    ("AUTO_CAPTION_FRENCH", {"FR", "FRA"}, {"french", "francais"}),
    ("AUTO_CAPTION_GERMAN", {"DE", "GER"}, {"german", "deutsch"}),
    ("AUTO_CAPTION_ITALIAN", {"IT", "ITA"}, {"italian", "italiano"}),
    ("AUTO_CAPTION_DUTCH", {"NL"}, {"dutch"}),
)
SUBS_NAME_NOISE = {
    "hcom", "bex", "expedia", "skyscanner", "sc", "tm", "mf", "sf", "lf", "midform",
    "shortform", "longform", "script", "scripts", "final", "copy", "of", "the", "in",
    "a", "and", "to", "de", "do", "da", "em", "draft", "video", "timeline", "mix",
    "master", "edit", "vo", "srt", "subs", "approved", "locked", "pdf", "docx", "txt",
    "en", "es", "it", "no", "v", "wip", "subtitles", "captions",
    "short", "mid", "long", "form",
}
# Codes that are also everyday words ("Rio DE Janeiro", "que hacer EN Madrid").
SUBS_CODE_WORDS = {"EN", "DE", "IT", "ES", "BR"}
SUBS_DATE_FORMATS = ("%a %b %d %Y %H:%M:%S", "%a %b %d %H:%M:%S %Y", "%Y-%m-%d %H:%M:%S",
                     "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S",
                     "%d/%m/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M:%S %p", "%d %b %Y %H:%M:%S")


# ------------------------------------------------- names: language + matching
def _subs_name_parts(name):
    """(tokens, language) for a timeline name or script file name.
    A language code counts when it sits at either end of the name
    ("Rio de Janeiro - PT", "EN_Rio_v2"), or is in capitals in a name
    that isn't all capitals. Codes that are also words (DE, EN, IT, ES)
    never count from the middle of an ALL-CAPS name, so RIO_DE_JANEIRO_PT
    is Portuguese, not German."""
    stem = name
    if os.path.splitext(name)[1].lower() in SUBS_SCRIPT_TYPES:
        stem = os.path.splitext(name)[0]
    stem = re.sub(r"([a-z\u00df-\u00ff])([A-Z])", r"\1 \2", stem)        # FortLauderdale
    raw = [t for t in re.split(r"[^0-9A-Za-z\u00c0-\u024f]+", stem) if t]
    mixed = any(ch.islower() for ch in stem)

    def is_filler(tok):
        low = _fold_accents(tok).lower()
        return low.isdigit() or bool(re.fullmatch(r"v\d+", low)) or (
            low in SUBS_NAME_NOISE and tok.upper() not in SUBS_CODE_WORDS)

    core = [i for i, tok in enumerate(raw) if not is_filler(tok)]
    edges = {core[0], core[-1]} if core else set()
    sure, maybe, taken = None, None, set()
    for i, tok in enumerate(raw):
        low, up = _fold_accents(tok).lower(), tok.upper()
        for attr, codes, words in SUBS_NAME_LANGUAGES:
            if low in words:
                sure, hit = sure or attr, True
            elif up in codes and up not in SUBS_CODE_WORDS and (tok.isupper() or i in edges):
                sure, hit = sure or attr, True
            elif up in codes and (i in edges or (tok.isupper() and mixed)):
                maybe, hit = maybe or attr, True
            else:
                continue
            taken.add(i)
            break
    tokens = []
    for i, tok in enumerate(raw):
        low = _fold_accents(tok).lower()
        if i in taken or low in SUBS_NAME_NOISE or low.isdigit() or re.fullmatch(r"v\d+", low) or len(low) < 2:
            continue
        if low not in tokens:
            tokens.append(low)
    return tokens, sure or maybe


def _subs_token_likeness(a, b):
    if a == b:
        return 1.0
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 4 and long_.startswith(short):
        return 0.8
    if SequenceMatcher(None, a, b).ratio() >= 0.8:
        return 0.7
    common = len(os.path.commonprefix([a, b]))
    if common >= 3 and common >= len(short) - 1:
        return 0.5                         # "neis" ~ "neighborhoods"
    return 0.0


SUBS_SCRIPT_FOLDERS = {}    # script path -> the folder names it was found under ("Seattle / Best Views and Photo Spots")


def match_score(script_name, timeline_name):
    """Roughly 0..1 for how well a script fits a timeline name (a little
    over 1 when the languages agree too), or -1 when the two names state
    different languages. The file name is what has to fit. The folders the
    script was found in ("Seattle / What to Do for a Day") can only help:
    they vouch for words in the timeline name that the file name lacks,
    and stand in when the file is just called "script.pdf"."""
    s_tok, s_lang = _subs_name_parts(os.path.basename(script_name))
    f_tok, f_lang = _subs_name_parts(SUBS_SCRIPT_FOLDERS.get(script_name, ""))
    t_tok, t_lang = _subs_name_parts(timeline_name)
    s_lang = s_lang or f_lang                # scripts kept in an "EN" or "PT" folder
    s_tok = s_tok or f_tok
    if s_lang and t_lang and s_lang != t_lang:
        return -1.0
    if not s_tok or not t_tok:
        return 0.0

    def initials(x, ys):
        """'nyc' against ... new, york, city ..."""
        return len(x) >= 2 and any("".join(y[0] for y in ys[i:i + len(x)]) == x for i in range(len(ys) - len(x) + 1))

    def like(x, ys):
        best = max(_subs_token_likeness(x, y) for y in ys)
        return max(best, 0.8) if initials(x, ys) else best

    def cover(xs, ys):
        total = sum(min(len(x), 8) for x in xs)
        return sum(min(len(x), 8) * like(x, ys) for x in xs) / total

    s_all = s_tok + [f for f in f_tok if f not in s_tok]
    score = (cover(s_tok, t_tok) + cover(t_tok, s_all)) / 2
    # Both names lead with the place (HCOM-SEATTLE-..., "... - Tokyo - ...").
    # When each leads with a word the other doesn't have anywhere, they are
    # the same video for two different cities, however alike the rest is.
    def short_for(x, ys):
        """'edi' against edinburgh; 'ftl' against fort, lauderdale: its
        letters in order inside one word, or split over two words with the
        second part starting on the second word's first letter."""
        if not 2 <= len(x) <= 5:
            return False

        def inside(part, word):
            rest = iter(word)
            return part[0] == word[0] and all(ch in rest for ch in part)

        for i, y in enumerate(ys):
            if inside(x, y):
                return True
            if i + 1 < len(ys) and any(inside(x[:k], y) and inside(x[k:], ys[i + 1]) for k in range(1, len(x))):
                return True
        return False

    # timeline names get shortened (FTL, EDI), script names don't, so the
    # short-form test only runs one way
    clash = len(s_tok[0]) >= 3 and len(t_tok[0]) >= 2 and like(s_tok[0], t_tok) < 0.5 \
        and like(t_tok[0], s_all) < 0.5 and not short_for(t_tok[0], s_all)
    if s_lang and t_lang:
        score += 0.15                      # both say PT: the surest kind of match
    elif t_lang == "AUTO_CAPTION_ENGLISH":
        pass                               # a script with no tag is the English original
    elif s_lang or t_lang:
        score -= 0.05                      # only one names a language: fine, but second choice
    if clash:
        return score * 0.3
    if score >= 0.34 and re.search(r"(?<![0-9A-Za-z])MASTER(?![0-9A-Za-z])", timeline_name, re.I):
        score += 0.1                       # the master is the one that gets subtitled
    return score


def auto_assign(rows, scripts, timeline_names):
    """Fill the queue. rows: [{"timeline", "script", "lang"}] (blank = "").
    1. A row that already has a timeline gets the best unused script.
    2. Scripts still unused go to their best unused timeline, in free rows.
    Returns the scripts that found no home."""
    used_scripts = {r["script"] for r in rows if r["script"]}
    used_timelines = {r["timeline"] for r in rows if r["timeline"]}

    def changed(path):
        try:
            return os.path.getmtime(path)
        except Exception:
            return 0.0

    pairs = sorted(((round(match_score(s, r["timeline"]), 3), changed(s), i, s)
                    for i, r in enumerate(rows) if r["timeline"] and not r["script"]
                    for s in scripts if s not in used_scripts), reverse=True)
    for score, _when, i, s in pairs:
        if score >= 0.34 and not rows[i]["script"] and s not in used_scripts:
            rows[i]["script"] = s
            used_scripts.add(s)

    free = [s for s in scripts if s not in used_scripts]
    pairs = sorted(((round(match_score(s, t), 3), -timeline_names.index(t), changed(s), s, t)
                    for s in free for t in timeline_names if t not in used_timelines),
                   reverse=True)
    for score, _order, _when, s, t in pairs:
        if score < 0.34 or s in used_scripts or t in used_timelines:
            continue
        row = next((r for r in rows if not r["timeline"] and not r["script"]), None)
        if row is None:
            break
        row["timeline"], row["script"] = t, s
        used_scripts.add(s)
        used_timelines.add(t)
    return [s for s in scripts if s not in used_scripts]


def _subs_parse_date(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return None
    tries = [text, re.sub(r"^[A-Za-z]{3,9},? ", "", text)]        # with and without "Mon "
    tries += [re.sub(r"(\.\d+)?( ?[+-]\d\d:?\d\d| ?Z| [A-Z]{2,5})$", "", t) for t in list(tries)]
    for candidate in tries:
        for fmt in SUBS_DATE_FORMATS:
            try:
                return _time.mktime(_time.strptime(candidate, fmt))
            except Exception:
                continue
    return None


def _subs_modified(item):
    """(seconds, raw) for a media pool item's last-modified time."""
    raw = ""
    for key in ("Date Modified", "Modified Date", "Date Created", "Date Added"):
        try:
            raw = item.GetClipProperty(key) or ""
        except Exception:
            raw = ""
        if isinstance(raw, dict):
            raw = raw.get(key, "")
        stamp = _subs_parse_date(raw)
        if stamp is not None:
            return stamp, raw
    try:
        props = item.GetClipProperty() or {}
        for key, value in props.items():
            if "modif" in str(key).lower():
                return _subs_parse_date(value), value
    except Exception:
        pass
    return None, raw


def timelines_recent_first(project, media_pool, tell=None):
    """(timeline names, most recently modified first; whether dates were
    found). Timelines Resolve gives no date for go after the dated ones,
    newest-made first. tell(text) gets one line saying what Resolve
    answered when no date could be read at all."""
    by_name, samples = {}, []

    def walk(folder):
        for clip in folder.GetClipList() or []:
            try:
                if "timeline" in str(clip.GetClipProperty("Type") or "").lower():
                    by_name[clip.GetName()] = clip
            except Exception:
                pass
        for sub in folder.GetSubFolderList() or []:
            walk(sub)

    entries = []
    for i in range(1, int(project.GetTimelineCount()) + 1):
        tl = project.GetTimelineByIndex(i)
        if not tl:
            continue
        stamp = None
        try:
            stamp, raw = _subs_modified(tl.GetMediaPoolItem())
            samples.append(f"timeline item: {raw!r}")
        except Exception as exc:
            samples.append(f"GetMediaPoolItem failed: {exc}")
        entries.append([tl.GetName(), stamp, i])
    if any(e[1] is None for e in entries):
        try:
            walk(media_pool.GetRootFolder())
        except Exception as exc:
            samples.append(f"media pool walk failed: {exc}")
        for e in entries:
            if e[1] is None and e[0] in by_name:
                e[1], raw = _subs_modified(by_name[e[0]])
                samples.append(f"media pool item: {raw!r}")
        if not by_name:
            samples.append("no Type=Timeline items found in the media pool")
    dated = any(e[1] is not None for e in entries)
    entries.sort(key=lambda e: (0, -e[1]) if e[1] is not None else (1, -e[2]))
    if not dated and tell:
        seen = []
        for s in samples:
            if s not in seen:
                seen.append(s)
        tell("Resolve's answers for the modified date: " + "; ".join(seen[:3]))
    return [e[0] for e in entries], dated


def guess_vo_track(timeline):
    """The audio track holding the finished VO: HUMAN VO first, then any
    other VO / voice track, TEMP VO last. Empty tracks never win."""
    best = None
    for i in range(1, int(timeline.GetTrackCount("audio") or 0) + 1):
        name = (timeline.GetTrackName("audio", i) or "").lower()
        if not (timeline.GetItemListInTrack("audio", i) or []):
            continue
        if "human" in name and "vo" in name:
            rank = 0
        elif re.search(r"\bvo\b|voice|narrat", name) and "temp" not in name:
            rank = 1
        elif re.search(r"\bvo\b|voice", name):
            rank = 2
        else:
            continue
        if best is None or rank < best[0]:
            best = (rank, i)
    return best[1] if best else None


# -------------------------------------------------------------- script picker
def choose_script_files():
    """Pick several scripts at once. Resolve's own file box only takes one
    file, so on a Mac this uses the system's multi-select picker and falls
    back to Resolve's single-file box if that isn't available."""
    try:
        done = subprocess.run(
            ["/usr/bin/osascript", "-e", "activate",
             "-e", 'set picked to choose file with prompt "Choose the scripts (hold Cmd to pick several)"'
                   ' of type {"com.adobe.pdf", "org.openxmlformats.wordprocessingml.document",'
                   ' "public.plain-text", "pdf", "docx", "txt"} with multiple selections allowed',
             "-e", 'set out to ""',
             "-e", "repeat with f in picked",
             "-e", "set out to out & POSIX path of f & linefeed",
             "-e", "end repeat",
             "-e", "return out"],
            capture_output=True)
        out, err = _subs_utf8(done.stdout), _subs_utf8(done.stderr)
        if done.returncode == 0:
            return [l.strip() for l in out.split("\n") if l.strip()]
        if "-128" in err or "cancel" in err.lower():
            return []
    except Exception:
        pass
    try:
        path = fusion.RequestFile()
        return [str(path)] if path else []
    except Exception:
        return []


def scripts_in_folder(folder):
    """Every .pdf / .docx / .txt under this folder, subfolders included.
    Remembers which folders each one sits in, for matching. Hidden files
    and folders, and Word's ~$ lock files, are skipped."""
    found = []
    root = os.path.normpath(str(folder))
    try:
        for here, dirs, files in os.walk(root):
            depth = os.path.relpath(here, root).count(os.sep) + (0 if here == root else 1)
            dirs[:] = sorted(d for d in dirs if not d.startswith((".", "__"))) if depth < 6 else []
            for f in sorted(files):
                if f.startswith((".", "~")) or os.path.splitext(f)[1].lower() not in SUBS_SCRIPT_TYPES:
                    continue
                path = os.path.join(here, f)
                rel = os.path.relpath(here, root)
                parts = [os.path.basename(root)] + ([] if rel == "." else rel.split(os.sep))
                SUBS_SCRIPT_FOLDERS[path] = " / ".join(parts)
                found.append(path)
                if len(found) >= 2000:
                    return found
    except Exception:
        pass
    return found


def script_labels(scripts):
    """What each script is called in the dropdowns: its file name, with
    its folder in front when two files share a name."""
    names = [os.path.basename(s) for s in scripts]
    labels = []
    for s, name in zip(scripts, names):
        label = name
        if names.count(name) > 1:
            label = os.path.basename(os.path.dirname(s)) + " / " + name
        n = 2
        while label in labels:
            label = f"{name} ({n})"
            n += 1
        labels.append(label)
    return labels


# --------------------------------------------------------------------- dialog
def subtitles_dialog(timeline_names, state, note=""):
    """One pass of the queue dialog. UIManager can't refill a dropdown that
    is already on screen, so adding scripts closes this pass and the caller
    opens a fresh one with the new list.
    Returns ("run" | "add" | "folder" | "clear" | "match" | "cancel", state)."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"action": "cancel"}
    scripts = state["scripts"]
    labels = dict(zip(script_labels(scripts), scripts))

    row_widgets = []
    for i in range(SUBS_MAX_VIDEOS):
        row_widgets.append(ui.HGroup({"Spacing": 6, "Weight": 0}, [
            ui.Label({"Text": str(i + 1), "Weight": 0.04}),
            ui.ComboBox({"ID": f"SubsTL_{i}", "Weight": 0.40}),
            ui.ComboBox({"ID": f"SubsSC_{i}", "Weight": 0.36}),
            ui.ComboBox({"ID": f"SubsLG_{i}", "Weight": 0.20}),
        ]))

    dlg = dlg_disp.AddWindow(
        {"ID": "SubsDlg", "WindowTitle": "Script to Subtitles",
         "Geometry": [160, 120, 980, 640], "StyleSheet": PANEL_QSS},
        [ui.VGroup({"Spacing": 8}, [
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.Button({"ID": "BtnSubsAdd", "Text": "Add scripts..."}),
                ui.Button({"ID": "BtnSubsFolder", "Text": "Add a folder + subfolders..."}),
                ui.Button({"ID": "BtnSubsClear", "Text": "Clear"}),
                ui.Button({"ID": "BtnSubsMatch", "Text": "Match scripts to timelines"}),
            ]),
            ui.Label({"Text": f"{len(scripts)} script(s) loaded." if scripts else
                              "No scripts loaded yet. Add the city's script folder (subfolders are searched),"
                              " then check the matches below.",
                      "Weight": 0}),
            ui.HGroup({"Spacing": 6, "Weight": 0}, [
                ui.Label({"Text": "", "Weight": 0.04}),
                ui.Label({"Text": "Timeline (most recently changed first)" if state.get("dated", True)
                          else "Timeline (newest created first)", "Weight": 0.40}),
                ui.Label({"Text": "Script", "Weight": 0.36}),
                ui.Label({"Text": "Language", "Weight": 0.20}),
            ]),
        ] + row_widgets + [
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.Label({"Text": "Voice over track", "Weight": 0.2}),
                ui.ComboBox({"ID": "SubsVO", "Weight": 0.3}),
                ui.Label({"Text": "Times in the .srt", "Weight": 0.15}),
                ui.ComboBox({"ID": "SubsTime", "Weight": 0.35}),
            ]),
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.Label({"Text": "Caption lines", "Weight": 0.2}),
                ui.ComboBox({"ID": "SubsShape", "Weight": 0.3}),
                ui.Label({"Text": "Longest line when on two lines", "Weight": 0.3}),
                ui.ComboBox({"ID": "SubsWidth", "Weight": 0.2}),
            ]),
            ui.Label({"Text": "Save the .srt files in (blank = next to each script)", "Weight": 0}),
            ui.HGroup({"Spacing": 6, "Weight": 0}, [
                ui.LineEdit({"ID": "SubsDest", "Text": state.get("dest", ""), "PlaceholderText": "Folder"}),
                ui.Button({"ID": "BtnSubsDest", "Text": "Browse", "Weight": 0})]),
            ui.CheckBox({"ID": "SubsPlace", "Text": "Also put the captions on each timeline",
                         "Checked": state.get("place", True)}),
            ui.CheckBox({"ID": "SubsClear", "Text": "Clear any subtitles already on each timeline (all subtitle tracks)",
                         "Checked": state.get("clear", True)}),
            ui.Label({"ID": "SubsWarn", "Text": note, "WordWrap": True}),
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.Button({"ID": "BtnSubsCancel", "Text": "Cancel"}),
                ui.Button({"ID": "BtnSubsRun", "Text": "Make subtitles"})]),
        ])])
    ditems = dlg.GetItems()
    for i, row in enumerate(state["rows"]):
        tl, sc, lg = ditems[f"SubsTL_{i}"], ditems[f"SubsSC_{i}"], ditems[f"SubsLG_{i}"]
        tl.AddItem(SUBS_NONE)
        for name in timeline_names:
            tl.AddItem(name)
        if row["timeline"] in timeline_names:
            tl.CurrentIndex = timeline_names.index(row["timeline"]) + 1
        sc.AddItem(SUBS_NONE)
        for label in labels:
            sc.AddItem(label)
        if row["script"] in scripts:
            sc.CurrentIndex = scripts.index(row["script"]) + 1
        lg.AddItem(SUBS_LANG_FROM_NAME)
        for label, _attr in SUBS_LANGUAGES:
            lg.AddItem(label)
        lang_labels = [SUBS_LANG_FROM_NAME] + [l for l, _a in SUBS_LANGUAGES]
        if row.get("lang") in lang_labels:
            lg.CurrentIndex = lang_labels.index(row["lang"])
    ditems["SubsVO"].AddItem(SUBS_VO_AUTO)
    for n in range(1, 17):
        ditems["SubsVO"].AddItem(f"A{n}")
    ditems["SubsVO"].CurrentIndex = int(state.get("vo", 0))
    for n in SUBS_LINE_OPTIONS:
        ditems["SubsWidth"].AddItem(str(n))
    ditems["SubsWidth"].CurrentIndex = SUBS_LINE_OPTIONS.index(state.get("width", SUBS_LINE_DEFAULT))
    for label in SUBS_TIMEBASES:
        ditems["SubsTime"].AddItem(label)
    ditems["SubsTime"].CurrentIndex = 1 if state.get("zero") else 0
    for label in SUBS_SHAPES:
        ditems["SubsShape"].AddItem(label)
    ditems["SubsShape"].CurrentIndex = min(len(SUBS_SHAPES) - 1, max(0, int(state.get("shape", 0) or 0)))

    def read():
        rows = []
        for i in range(SUBS_MAX_VIDEOS):
            tl = ditems[f"SubsTL_{i}"].CurrentText or SUBS_NONE
            sc = ditems[f"SubsSC_{i}"].CurrentText or SUBS_NONE
            rows.append({"timeline": "" if tl == SUBS_NONE else tl,
                         "script": labels.get(sc, ""),
                         "lang": ditems[f"SubsLG_{i}"].CurrentText or SUBS_LANG_FROM_NAME})
        return {"scripts": scripts, "rows": rows, "dated": state.get("dated", True),
                "vo": int(ditems["SubsVO"].CurrentIndex),
                "width": int(ditems["SubsWidth"].CurrentText or SUBS_LINE_DEFAULT),
                "zero": int(ditems["SubsTime"].CurrentIndex) == 1,
                "shape": int(ditems["SubsShape"].CurrentIndex or 0),
                "dest": (ditems["SubsDest"].Text or "").strip(),
                "place": bool(ditems["SubsPlace"].Checked),
                "clear": bool(ditems["SubsClear"].Checked)}

    def leave(action):
        def handler(_ev):
            result["action"] = action
            result["state"] = read()
            dlg_disp.ExitLoop()
        return handler

    def on_run(_ev):
        s = read()
        used = [r for r in s["rows"] if r["timeline"] or r["script"]]
        if not used:
            ditems["SubsWarn"].Text = "Pick at least one timeline and its script."
            return
        if any(not r["timeline"] or not r["script"] for r in used):
            ditems["SubsWarn"].Text = "Every row in use needs both a timeline and a script."
            return
        names = [r["timeline"] for r in used]
        if len(set(names)) != len(names):
            ditems["SubsWarn"].Text = "The same timeline is picked twice."
            return
        result["action"], result["state"] = "run", s
        dlg_disp.ExitLoop()

    def on_dest(_ev):
        try:
            path = fusion.RequestDir()
            if path:
                ditems["SubsDest"].Text = str(path)
        except Exception:
            ditems["SubsWarn"].Text = "Folder browser unavailable -- paste the path."

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnSubsAdd.Clicked = guard(leave("add"))
    dlg.On.BtnSubsFolder.Clicked = guard(leave("folder"))
    dlg.On.BtnSubsClear.Clicked = guard(leave("clear"))
    dlg.On.BtnSubsMatch.Clicked = guard(leave("match"))
    dlg.On.BtnSubsDest.Clicked = guard(on_dest)
    dlg.On.BtnSubsRun.Clicked = guard(on_run)
    dlg.On.BtnSubsCancel.Clicked = on_cancel
    dlg.On.SubsDlg.Close = on_cancel
    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "subtitles dialog")
    dlg.Hide()
    release_log_widget()
    return result["action"], result.get("state", state)


def _subs_blank_rows():
    return [{"timeline": "", "script": "", "lang": SUBS_LANG_FROM_NAME} for _ in range(SUBS_MAX_VIDEOS)]


def ask_subtitles(project, media_pool, pick_files=None, pick_folder=None, dialog=None):
    """The dialog loop. Returns the final state, or None if cancelled."""
    pick_files = pick_files or choose_script_files
    pick_folder = pick_folder or (lambda: fusion.RequestDir())
    dialog = dialog or subtitles_dialog
    names, dated = timelines_recent_first(project, media_pool, tell=lambda text: log("  (" + text + ")"))
    if not names:
        log("No timelines in this project.")
        return None
    if not dated:
        log("  (Resolve didn't give modified dates for the timelines, so they're"
            " listed newest-created first instead.)")
    SUBS_SCRIPT_FOLDERS.clear()
    state = {"scripts": [], "rows": _subs_blank_rows(), "vo": 0, "dated": dated,
             "width": SUBS_LINE_DEFAULT, "shape": 0, "zero": False, "dest": "", "place": True,
             "clear": True}
    note = ""
    while True:
        action, state = dialog(names, state, note)
        note = ""
        if action == "run":
            return state
        if action == "cancel":
            return None
        if action == "clear":
            state["scripts"], state["rows"] = [], _subs_blank_rows()
            SUBS_SCRIPT_FOLDERS.clear()
            continue
        found = ""
        if action in ("add", "folder"):
            if action == "add":
                new = pick_files() or []
            else:
                folder = pick_folder()
                new = scripts_in_folder(str(folder)) if folder else []
                if folder:
                    where = os.path.basename(os.path.normpath(str(folder)))
                    places = {os.path.dirname(p) for p in new}
                    found = (f"Found {len(new)} script(s) in '{where}'"
                             + (f" across {len(places)} folder(s)" if len(places) > 1 else "") + ". ")
            new = [p for p in new if os.path.splitext(p)[1].lower() in SUBS_SCRIPT_TYPES]
            have, added = {os.path.normpath(p) for p in state["scripts"]}, []
            for p in new:
                if os.path.normpath(p) not in have:
                    have.add(os.path.normpath(p))
                    added.append(p)
            state["scripts"] = state["scripts"] + added
            if not added:
                note = found + "No new .pdf, .docx or .txt scripts were added."
                continue
        if action == "match":
            for row in state["rows"]:
                row["script"] = ""
        left = auto_assign(state["rows"], state["scripts"], names)
        note = found
        if left:
            listed = ", ".join(os.path.basename(s) for s in left[:4]) + ("..." if len(left) > 4 else "")
            if all(r["timeline"] and r["script"] for r in state["rows"]):
                note += (f"All {SUBS_MAX_VIDEOS} rows are full. {len(left)} script(s) are left"
                         f" for the next run: {listed}")
            else:
                note += (f"{len(left)} script(s) have no timeline in this project that fits by name"
                         f" -- pick by hand if needed: {listed}")


# ------------------------------------------------------------------- the work
def timeline_start_seconds(timeline, fps):
    """What the first frame of the timeline is called, in seconds: 3600.0
    for a 01:00:00:00 start. Read off the start timecode itself, because
    start frame / frame rate lands 3.6 s past the hour on a 29.97 or
    23.976 timeline that isn't drop-frame."""
    try:
        m = re.fullmatch(r"\s*(\d+):(\d+):(\d+)[:;.](\d+)\s*", str(timeline.GetStartTimecode() or ""))
        if m:
            h, mi, s, f = (int(x) for x in m.groups())
            return h * 3600 + mi * 60 + s + f / max(1.0, float(round(fps)))
    except Exception:
        pass
    return int(timeline.GetStartFrame() or 0) / fps


def make_subtitles_for(project, media_pool, timeline, script, lang_label, state, listen=None):
    """One video. Returns a result row; never raises."""
    listen = listen or listen_to_track
    name = timeline.GetName()
    out = {"timeline": name, "script": os.path.basename(script), "ok": False, "skipped": []}
    try:
        lines = read_script_text(script)
    except ImportError:
        out["why"] = "python-docx isn't installed in Resolve's Python -- use the PDF of the script"
        return out
    except Exception as exc:
        out["why"] = f"couldn't read the script ({exc})"
        return out
    if not lines:
        out["why"] = "no text found in the script (a scanned PDF?)"
        return out
    track = int(state.get("vo", 0)) or guess_vo_track(timeline)
    if not track or track > int(timeline.GetTrackCount("audio") or 0):
        out["why"] = "couldn't find a VO track with audio on it -- pick the track number"
        return out
    out["track"] = f"A{track} {timeline.GetTrackName('audio', track) or ''}".strip()
    lang = dict(SUBS_LANGUAGES).get(lang_label)
    if not lang:
        lang = _subs_name_parts(name)[1] or _subs_name_parts(os.path.basename(script))[1] or "AUTO_CAPTION_AUTO"
    out["language"] = next((l for l, a in SUBS_LANGUAGES if a == lang), "Auto detect")
    try:
        opened = open_timeline(project, timeline, sleep=state.get("sleep"))
        if opened is None:
            out["why"] = "Resolve wouldn't switch to this timeline"
            return out
        timeline = opened
        del SUBS_LISTEN_NOTES[:]
        out["tracks_before"] = subtitle_tracks_brief(timeline)
        heard = listen(timeline, track, lang)
    except Exception as exc:
        out["why"] = f"Resolve's transcription failed ({exc})"
        return out
    notes = [n for n in SUBS_LISTEN_NOTES if n != "mix"]
    out["from_mix"] = "mix" in SUBS_LISTEN_NOTES
    if heard is None:
        out["why"] = "Resolve wouldn't start the transcription (it needs Resolve Studio)"
        out["notes"] = notes
        return out
    if not heard:
        out["why"] = f"Resolve made no captions from {out['track']}, or from the whole timeline"
        out["notes"] = notes
        return out
    fps = timeline_timing(timeline)["fps"]
    single, two = _subs_shape(state)
    caps, info = script_to_captions(lines, heard, state["width"], fps, single, two)
    if not caps:
        out["why"] = "nothing in the script matched what was said -- is it the right script?"
        return out
    coverage = info["matched"] / max(1, info["heard_words"])
    try:
        dest = os.path.expanduser(state.get("dest") or "") or os.path.dirname(script)
        os.makedirs(dest, exist_ok=True)
        out["srt"] = os.path.join(dest, f"{_stems_safe_name(name) or 'subtitles'}.srt")
        offset = 0.0 if state.get("zero") else timeline_start_seconds(timeline, fps)
        with open(out["srt"], "w", encoding="utf-8") as fh:
            fh.write(captions_to_srt(caps, offset))
    except Exception as exc:
        out["why"] = f"couldn't write the .srt ({exc})"
        return out
    timing = timeline_timing(timeline)
    out["timing"] = (f"{timing['label']} fps, "
                     + {True: "drop-frame", False: "not drop-frame", None: "drop-frame unknown"}[timing["drop"]]
                     + (f", starts {timing['start']}" if timing["start"] else "")
                     + f"; first caption at {_subs_stamp(caps[0]['start'] + offset)}")
    out.update(ok=True, captions=len(caps), coverage=coverage, skipped=info["skipped"],
               unscripted=info["unscripted"], holes=info.get("holes", []), caps=caps, placed=None,
               lines=len(lines), two_up=info.get("two_up", False), versions=info.get("versions", 0))
    if state.get("clear") and not state.get("place"):
        # Nothing is going on the timeline, but the old subtitles were asked
        # to go: do it now that the new captions exist as a file.
        try:
            n_tracks, n_caps, left, _keep = clear_subtitle_tracks(timeline)
            if n_caps or left:
                out["cleared"] = (f"{n_caps} caption(s) on {n_tracks} subtitle track(s)"
                                  + (f"; {left} wouldn't delete" if left else ""))
        except Exception as exc:
            out["cleared"] = f"couldn't clear them ({exc})"
    if state.get("place"):
        # Resolve lays an imported .srt out from its own zero, so the copy
        # that goes on the timeline always counts from zero. It also adds
        # captions after the ones a timeline already has, so with "clear"
        # ticked the old ones go first. If the new ones then don't land,
        # the old ones are written out as .srt files beside the new one.
        place_path = out["srt"]
        was_there = []
        try:
            if state.get("clear"):
                was_there = subtitles_on_timeline(timeline, fps)
        except Exception:
            pass
        try:
            if offset:
                folder = os.path.join(tempfile.gettempdir(), "infinite_forms_subtitles")
                os.makedirs(folder, exist_ok=True)
                place_path = os.path.join(folder, os.path.basename(out["srt"]))
                with open(place_path, "w", encoding="utf-8") as fh:
                    fh.write(captions_to_srt(caps))
            first = int(timeline.GetStartFrame()) + int(round(caps[0]["start"] * fps))
            out["placed"] = place_srt_on_timeline(media_pool, timeline, place_path, sleep=state.get("sleep"), project=project,
                                                  first_frame=first, count=len(caps), clear_first=bool(state.get("clear")))
            out["place_note"] = "; ".join(SUBS_PLACE_NOTES)
            if SUBS_PLACE_CLEARED:
                out["cleared"] = SUBS_PLACE_CLEARED[0]
        except Exception as exc:
            out["placed"] = False
            out["place_note"] = f"stopped ({exc})"
        if not out["placed"] and was_there and SUBS_PLACE_CLEARED:
            saved = []
            for i, _name, old_caps in was_there:
                try:
                    path = os.path.splitext(out["srt"])[0] + f" - subtitles before (ST{i}).srt"
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(captions_to_srt(old_caps, offset))
                    saved.append(os.path.basename(path))
                except Exception:
                    pass
            out["kept"] = saved
    out["tracks_after"] = subtitle_tracks_brief(timeline)
    out["listen_notes"] = [n for n in SUBS_LISTEN_NOTES if n != "mix"]
    return out


def subtitles_report(results):
    done = [r for r in results if r["ok"]]
    header = [f"{len(done)} of {len(results)} video(s) subtitled."]
    if any(r.get("placed") is False for r in done):
        header.append("Some captions couldn't be placed on their timeline -- drag the .srt in"
                      " from the Media Pool (bin \"Script to Subtitles\").")
    if any(r.get("holes") for r in done):
        header.append("Some VO isn't in its script, so it has no captions. The spots are listed below.")
    low = [r["timeline"] for r in done if r["coverage"] < 0.8]
    if low:
        header.append("Check these, the script and the VO differ a lot: " + ", ".join(low))
    body = []
    for r in results:
        body.append(r["timeline"])
        body.append(f"     script: {r['script']}" + (f" ({r['lines']} lines read)" if r.get("lines") else ""))
        if not r["ok"]:
            body.append(f"     FAILED: {r['why']}")
            body.extend(f"          {n}" for n in r.get("notes", []))
            body.append("")
            continue
        body.append(f"     {r['captions']} captions from {r['track']} ({r['language']}),"
                    f" {r['coverage']:.0%} of the VO matched the script"
                    + (f", {r['unscripted']} spoken word(s) not in the script" if r["unscripted"] else ""))
        if r.get("timing"):
            body.append(f"     timeline: {r['timing']}")
        body.append(f"     {r['srt']}"
                    + ("   [on the timeline]" if r.get("placed") else ""))
        if r.get("placed"):
            body.append(f"     captions are on subtitle track {r.get('place_note') or '(new)'}")
        elif r.get("placed") is False:
            body.append(f"     NOT put on the timeline: {r.get('place_note') or 'Resolve gave no reason'}")
        if r.get("cleared"):
            body.append(f"     cleared the subtitles that were already there: {r['cleared']}")
        if r.get("kept"):
            body.append("     the cleared subtitles are saved beside the new .srt: " + ", ".join(r["kept"]))
        if r.get("tracks_before") is not None:
            body.append(f"     subtitle tracks before: {r['tracks_before']}")
            body.append(f"     subtitle tracks after:  {r.get('tracks_after', '?')}")
        for n in r.get("listen_notes", []):
            body.append(f"     listening: {n}")
        if r["skipped"]:
            body.append(f"     left out as not spoken: {len(r['skipped'])} line(s)")
        if r.get("from_mix"):
            body.append(f"     nothing came from {r['track']} on its own, so this was timed from the whole")
            body.append("     timeline as it plays (music and all). Worth a closer check.")
        if r.get("versions"):
            body.append("     this script has the VO text in it more than once (drafts side by side, or notes")
            body.append(f"     quoting it). The captions use the version that was voiced; {r['versions']} line(s) of")
            body.append("     the others were set aside.")
        if r.get("two_up"):
            body.append("     this script has two languages side by side and the PDF came through reading")
            body.append("     straight across both. The other language was taken out; check for stray words.")
        for start, end, text in r.get("holes", []):
            body.append(f"     NO CAPTION {_subs_stamp(start)[3:8]} to {_subs_stamp(end)[3:8]}: the VO says"
                        f" \"{text[:70]}\" but the script doesn't")
        body.append("")
    if len(done) == 1:
        r = done[0]
        if r["skipped"]:
            body.append("Left out as not spoken -- check nothing here is VO:")
            body.extend(f"     {s[:90]}" for s in r["skipped"][:40])
            body.append("")
        body.append("Captions:")
        body.extend(f"{_subs_stamp(c['start'])[:-4]}  " + "  /  ".join(c["lines"]) for c in r["caps"])
    return header, body


def on_script_to_subtitles(ev):
    project, timeline, media_pool = get_context()
    if not project:
        log("No project open.")
        return
    state = ask_subtitles(project, media_pool)
    if not state:
        log("Script to Subtitles cancelled.")
        return
    by_name = {}
    for i in range(1, int(project.GetTimelineCount()) + 1):
        tl = project.GetTimelineByIndex(i)
        if tl:
            by_name[tl.GetName()] = tl
    queue = [r for r in state["rows"] if r["timeline"] and r["script"]]
    log(f"Script to Subtitles -- {len(queue)} video(s) queued. Resolve transcribes each"
        f" VO in turn; allow a minute or two per video.")
    shape = min(len(SUBS_SHAPES) - 1, max(0, int(state.get("shape", 0) or 0)))
    log(f"  Caption lines: {SUBS_SHAPES[shape].lower()}"
        + (f" (two-line captions up to {state['width']} a line)" if shape != 1 else "") + ".")
    results = []
    try:
        for n, row in enumerate(queue, 1):
            tl = by_name.get(row["timeline"])
            if not tl:
                results.append({"timeline": row["timeline"], "script": os.path.basename(row["script"]),
                                "ok": False, "why": "timeline not found", "skipped": []})
                continue
            log(f"  {n}/{len(queue)}  {row['timeline']}")
            r = make_subtitles_for(project, media_pool, tl, row["script"], row["lang"], state)
            results.append(r)
            log("       " + (f"{r['captions']} captions -> {r['srt']}" if r["ok"] else f"FAILED: {r['why']}"))
    finally:
        if timeline:
            try:
                project.SetCurrentTimeline(timeline)
            except Exception:
                pass
    subtitles_finish_run(media_pool)
    header, body = subtitles_report(results)
    for line in header:
        log("  " + line)
    report_dialog("Script to Subtitles", header, body)


def sort_dialog(project, media_pool):
    """Blocking dialog: shoot-notes docx, destination folder, preview
    toggle. Returns dict or None."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"params": None}

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER)
    source_parent = raw_folder or root
    dest_names = [f.GetName() for f in source_parent.GetSubFolderList()
                  if not f.GetName().lower().startswith("theme")
                  and f.GetName() != SORT_EXTRAS_NAME]

    dlg = dlg_disp.AddWindow(
        {
            "ID": "SortDlg",
            "WindowTitle": "Sort by Shoot Notes",
            "Geometry": [200, 200, 480, 300],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.Label({"Text": "Client"}),
                    ui.ComboBox({"ID": "SortClientCombo"}),
                    ui.Label({"Text": "Shoot notes (.docx)"}),
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.LineEdit({"ID": "SortNotesPath",
                                     "PlaceholderText": "Path to the shoot notes"}),
                        ui.Button({"ID": "BtnSortBrowse", "Text": "Browse", "Weight": 0}),
                    ]),
                    ui.Label({"Text": f"Destination folder (inside"
                                       f" {source_parent.GetName()})"}),
                    ui.ComboBox({"ID": "SortDestCombo"}),
                    ui.CheckBox({"ID": "SortPreview",
                                 "Text": "Preview only -- log the plan, move nothing",
                                 "Checked": True}),
                    ui.Label({"ID": "SortWarn", "Text": ""}),
                    ui.HGroup({"Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnSortCancel", "Text": "Cancel"}),
                        ui.Button({"ID": "BtnSortRun", "Text": "Run"}),
                    ]),
                ],
            )
        ],
    )

    ditems = dlg.GetItems()
    ditems["SortClientCombo"].AddItem("Skyscanner -- sort bins + report")
    ditems["SortClientCombo"].AddItem("Expedia -- report only (no sorting)")
    for name in dest_names:
        ditems["SortDestCombo"].AddItem(name)

    def on_browse(_ev):
        try:
            path = fusion.RequestFile()
            if path:
                ditems["SortNotesPath"].Text = str(path)
        except Exception:
            ditems["SortWarn"].Text = "File browser unavailable -- paste the path."

    def on_run(_ev):
        notes_path = (ditems["SortNotesPath"].Text or "").strip()
        if not notes_path or not os.path.isfile(notes_path):
            ditems["SortWarn"].Text = "Shoot notes file not found -- check the path."
            return
        if not notes_path.lower().endswith(".docx"):
            ditems["SortWarn"].Text = "Shoot notes must be .docx."
            return
        dest_name = ditems["SortDestCombo"].CurrentText
        if not dest_name:
            ditems["SortWarn"].Text = "No destination folder selected."
            return
        client_text = ditems["SortClientCombo"].CurrentText or ""
        result["params"] = {
            "client": "expedia" if client_text.startswith("Expedia") else "skyscanner",
            "notes_path": notes_path,
            "dest_name": dest_name,
            "preview": bool(ditems["SortPreview"].Checked),
        }
        dlg_disp.ExitLoop()

    def on_cancel(_ev):
        dlg_disp.ExitLoop()

    dlg.On.BtnSortBrowse.Clicked = guard(on_browse)
    dlg.On.BtnSortRun.Clicked = guard(on_run)
    dlg.On.BtnSortCancel.Clicked = on_cancel
    dlg.On.SortDlg.Close = on_cancel

    hold_log_widget()
    dlg.Show()
    run_loop_resilient(dlg_disp, "setup dialog")
    dlg.Hide()
    release_log_widget()
    return result["params"]


def on_sort_shoot_notes(ev):
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return

    params = sort_dialog(project, media_pool)
    if not params:
        log("Sort by Shoot Notes cancelled.")
        return

    client = params.get("client", "skyscanner")
    try:
        if client == "expedia":
            destination, themes = parse_bex_shoot_notes(params["notes_path"])
        else:
            destination, themes = parse_shoot_notes(params["notes_path"])
    except ImportError:
        log("python-docx is not installed in Resolve's Python -- run the"
            " install_python_docx script.")
        return
    except Exception:
        log(f"Could not parse the shoot notes:\n{traceback.format_exc()}")
        return

    n_pois = sum(len(t["pois"]) for t in themes)
    kind = "neighbourhood(s)" if client == "expedia" else "theme(s)"
    log(f"Shoot notes parsed ({client}): destination '{destination}',"
        f" {len(themes)} {kind}, {n_pois} checklist item(s).")
    if not themes:
        log("No theme/neighbourhood rows found -- is this the right"
            " client's shoot-notes document?")
        return

    # The destination's own name must never be a distinctive matching
    # token ('Vienna Concert House' vs 'Vienna Operahouse'). In Expedia
    # mode the neighbourhood names get the same treatment -- 'Alcudia
    # Beach' must not token-match 'Alcudia Medieval City Walls' just for
    # being in Alcudia.
    SORT_EXTRA_GENERIC.clear()
    for source in (destination or "", params["dest_name"]):
        SORT_EXTRA_GENERIC.update(
            w for w in _sort_norm(source).split() if len(w) >= 4)
    nbh_tokens = None
    if client == "expedia":
        nbh_tokens = {
            theme["num"]: {w for w in _sort_norm(
                theme["name"].split("\u2014")[0]).split() if len(w) >= 4}
            for theme in themes}

    root = media_pool.GetRootFolder()
    raw_folder = find_folder_by_name(root, SORT_PARENT_FOLDER) or root
    dest_folder = get_subfolder(raw_folder, params["dest_name"])
    if not dest_folder:
        log(f"Destination folder '{params['dest_name']}' not found.")
        return

    # --- Find POI folders structurally, at any depth --------------------
    poi_folders = collect_poi_folders(dest_folder, [])
    log(f"Found {len(poi_folders)} POI folder(s) under"
        f" '{dest_folder.GetName()}'.")

    # --- Build the plan --------------------------------------------------
    plan = []   # (folder, theme or None, poi or None, tier)
    for sub in poi_folders:
        tier, theme, poi = _sort_best_match(sub.GetName(), themes,
                                            nbh_tokens=nbh_tokens)
        plan.append((sub, theme, poi, tier))

    tag = {4: "exact", 3: "contains", 2: "fuzzy", 1: "token"}
    matched_poi_keys = set()
    for theme in themes:
        color = SORT_FOLDER_COLORS[(theme["num"] - 1) % len(SORT_FOLDER_COLORS)]
        matched_here = [(f, p, t) for f, th, p, t in plan if th is theme]
        if not matched_here:
            continue
        log(f"Theme {theme['num']} - {theme['name']} [{color}]:")
        for folder, poi, tier in matched_here:
            matched_poi_keys.add((theme["num"], poi["label"]))
            log(f"    {folder.GetName()} -> {poi['label']} - "
                f"{poi['title'][:40]} ({tag[tier]})")
    extras_folders = [f for f, th, p, t in plan if th is None]
    if extras_folders:
        log(f"{SORT_EXTRAS_NAME}: "
            + ", ".join(f.GetName() for f in extras_folders))

    # POIs from the notes that no folder matched
    unfound_pois = []
    total_pois = 0
    for theme in themes:
        for poi in theme["pois"]:
            total_pois += 1
            if (theme["num"], poi["label"]) not in matched_poi_keys:
                unfound_pois.append(f"{poi['label']} - {poi['title'][:35]}")
    if unfound_pois:
        log(f"POIs in the notes with no matching footage ({len(unfound_pois)}):")
        for name in unfound_pois:
            log(f"    {name}")

    # Tally: regular items vs contingency, counted separately
    regular_total = contingency_total = 0
    regular_hit = contingency_hit = 0
    for theme in themes:
        for poi in theme["pois"]:
            is_contingency = poi["label"].lower().startswith("contingency")
            hit = (theme["num"], poi["label"]) in matched_poi_keys
            if is_contingency:
                contingency_total += 1
                contingency_hit += hit
            else:
                regular_total += 1
                regular_hit += hit

    # Permission flags: any POI folder in scope whose name starts with *
    flagged = []
    for folder, theme, poi, tier in plan:
        raw_name = folder.GetName().strip()
        if raw_name.startswith("*"):
            entry = raw_name
            if poi is not None:
                entry += f"  ->  {poi['label']} - {poi['title'][:34]}"
                if poi.get("permission"):
                    entry += f"\n      notes: {poi['permission'][:90]}"
            flagged.append(entry)

    summary_lines = [
        f"Destination: {destination or params['dest_name']}",
        "",
        f"Checklist Items Tally: {regular_hit}/{regular_total}"
        + (f"   (contingency: {contingency_hit}/{contingency_total})"
           if contingency_total else ""),
        f"Folders going to {SORT_EXTRAS_NAME}: {len(extras_folders)}",
    ]
    if unfound_pois:
        summary_lines.append("")
        summary_lines.append(f"Missed ({len(unfound_pois)}):")
        MAX_LISTED = 12  # keep the dialog a sane height on big shoots
        for name in unfound_pois[:MAX_LISTED]:
            summary_lines.append(f"  \u2022 {name}")
        if len(unfound_pois) > MAX_LISTED:
            summary_lines.append(f"  ...and {len(unfound_pois) - MAX_LISTED}"
                                 f" more (full list in the log).")
    else:
        summary_lines.append("")
        summary_lines.append("Missed: none -- every checklist item has footage.")

    summary_lines.append("")
    if flagged:
        summary_lines.append(f"Check Permissions ({len(flagged)} flagged"
                             f" with * ):")
        for entry in flagged[:10]:
            summary_lines.append(f"  \u2022 {entry}")
        if len(flagged) > 10:
            summary_lines.append(f"  ...and {len(flagged) - 10} more"
                                 f" (full list in the log).")
        summary_lines.append("  Permission details may also be in the"
                             " shoot notes themselves.")
        log(f"Check Permissions -- {len(flagged)} folder(s) flagged with *:")
        for entry in flagged:
            log("  " + entry.replace("\n", " "))
    else:
        summary_lines.append("Check Permissions: no folders flagged"
                             " with * .")

    if client == "expedia":
        log("Expedia mode -- report only, no bins were moved.")
        summary_dialog("Shoot Notes Report (Expedia)", summary_lines
                       + ["", "REPORT ONLY -- Expedia mode never moves bins."])
        return

    if params["preview"]:
        log("Preview only -- nothing was moved. Untick the preview box to"
            " apply this plan.")
        summary_dialog("Sort Preview", summary_lines
                       + ["", "PREVIEW ONLY -- nothing was moved."])
        return

    # --- Apply -----------------------------------------------------------
    moved = move_fails = 0
    folder_color_ok = folder_color_fail = 0
    clip_ok = clip_fail = 0
    theme_folders = {}

    for folder, theme, poi, tier in plan:
        if theme is None:
            continue  # unmatched POIs travel with their parent to EXTRAS
        theme_name = f"Theme {theme['num']} - {theme['name']}"
        theme_folder = theme_folders.get(theme_name)
        if not theme_folder:
            theme_folder = ensure_subfolder(media_pool, dest_folder, theme_name)
            theme_folders[theme_name] = theme_folder
        if not theme_folder:
            log(f"  Could not create '{theme_name}'.")
            move_fails += 1
            continue
        poi_title = poi["title"].split(" (")[0].strip()
        poi_name = f"{poi['label']} - {poi_title}"
        target_parent = ensure_subfolder(media_pool, theme_folder, poi_name)
        if not target_parent:
            move_fails += 1
            log(f"  Could not create target folder for {folder.GetName()}.")
            continue
        try:
            ok = media_pool.MoveFolders([folder], target_parent)
        except Exception:
            ok = False
        if ok:
            moved += 1
        else:
            move_fails += 1
            log(f"  Failed to move: {folder.GetName()}")

    # Everything left over (containers with only unmatched POIs, loose
    # unmatched folders) moves wholesale into EXTRAS, structure intact.
    extras_moved = 0
    extras_target = None
    for child in list(dest_folder.GetSubFolderList()):
        name = child.GetName()
        if name.startswith("Theme ") or name == SORT_EXTRAS_NAME:
            continue
        if extras_target is None:
            extras_target = ensure_subfolder(media_pool, dest_folder,
                                             SORT_EXTRAS_NAME)
        try:
            if extras_target and media_pool.MoveFolders([child], extras_target):
                extras_moved += 1
            else:
                log(f"  Failed to move to {SORT_EXTRAS_NAME}: {name}")
        except Exception:
            log(f"  Failed to move to {SORT_EXTRAS_NAME}: {name}")

    # --- Colour ------------------------------------------------------------
    for theme in themes:
        theme_name = f"Theme {theme['num']} - {theme['name']}"
        theme_folder = theme_folders.get(theme_name)
        if not theme_folder:
            continue
        color = SORT_FOLDER_COLORS[(theme["num"] - 1) % len(SORT_FOLDER_COLORS)]
        clip_color = SORT_CLIP_COLOR[color]

        def color_folders(folder):
            nonlocal folder_color_ok, folder_color_fail
            if try_set_folder_color(folder, color):
                folder_color_ok += 1
            else:
                folder_color_fail += 1
            for sub in folder.GetSubFolderList():
                color_folders(sub)

        color_folders(theme_folder)
        c_ok, c_fail = color_clips_recursive(theme_folder, clip_color)
        clip_ok += c_ok
        clip_fail += c_fail
        log(f"  {theme_name}: clips coloured {clip_color} ({c_ok} ok"
            + (f", {c_fail} failed" if c_fail else "") + ")")

    log(f"Sort done. Moved {moved} POI folder(s) ({move_fails} failed),"
        f" {extras_moved} folder(s) to {SORT_EXTRAS_NAME},"
        f" coloured {clip_ok} clip(s).")
    if folder_color_fail and not folder_color_ok:
        log("Note: bin label colours aren't scriptable on this build --"
            " right-click each Theme folder > colour to label them"
            " manually. All clips inside are already coloured.")

    summary_dialog("Sort Complete", summary_lines + [
        "",
        f"Moved {moved} POI folder(s), {extras_moved} to {SORT_EXTRAS_NAME}.",
        f"Coloured {clip_ok} clip(s).",
    ])


# ---------------------------------------------------------------------------
# Bin Finder -- search every bin by name/path and jump the Media Pool to
# it. Ported from the bin_finder_poc script: scans bin NAMES only (never
# GetClipList), so it stays fast on huge pools.
# ---------------------------------------------------------------------------
BIN_FINDER_RESULT_LIMIT = 100

# Pages that actually show a Media Pool. Jumping to a bin from anywhere
# else changes the pool's current folder with nothing on screen to show
# it -- which is exactly why "open from the Colour page" looked broken.
BIN_FINDER_POOL_PAGES = ("media", "cut", "edit")

# Where to land when a switch IS needed. Edit, not Media: this is an
# editor's tool, and the bin is wanted next to the timeline rather than in
# the ingest view.
BIN_FINDER_JUMP_PAGE = "edit"

# Arrow keys work in the RESULT LIST unconditionally (Tab into it from the
# search box). This flag additionally puts Up/Down/Enter on the search
# field itself, so you never have to leave it. It is off by default only
# because UIManager builds differ in whether enabling KeyPress on a text
# field still lets normal typing through -- if typing still works with this
# on, leave it on and you get arrows without tabbing.
BIN_FINDER_TRY_KEY_EVENTS = False

# Logs what triggered each open, and every key the list receives. Useful
# while confirming double-click/Enter actually arrive on a given build;
# turn off once it is all behaving.
BIN_FINDER_DEBUG_EVENTS = True

# Qt key codes, for the optional KeyPress path above.
_QT_KEY_UP = 16777235
_QT_KEY_DOWN = 16777237
_QT_KEY_RETURN = 16777220
_QT_KEY_ENTER = 16777221
_QT_KEY_ESCAPE = 16777216


def index_bins(media_pool, include_clips=False):
    """-> ordered list of entries for every bin -- and, optionally, every
    clip/file name too (so searches like '.png' find image files; opening
    a clip result opens its bin).

    Each entry carries the pre-lowercased name/path the scorer wants, the
    tree depth (used to break score ties in favour of shallower bins), and
    Resolve's own stale flag."""
    entries = []

    # The reference implementation refreshes first, and it matters in
    # collaboration mode: without it the walk can index folders Resolve
    # already considers gone.
    try:
        media_pool.RefreshFolders()
    except Exception:
        pass

    def walk(folder, parent_path="", depth=0):
        try:
            name = folder.GetName() or ("Media Pool" if depth == 0 else "Untitled Bin")
        except Exception:
            name = "Untitled Bin"
        path = f"{parent_path} / {name}" if parent_path else name
        try:
            is_stale = bool(folder.GetIsFolderStale())
        except Exception:
            is_stale = False
        entries.append({"name": name, "path": path, "folder": folder,
                        "kind": "bin", "depth": depth,
                        "name_lower": name.lower(), "path_lower": path.lower(),
                        "stale": is_stale})
        if include_clips:
            try:
                clips = folder.GetClipList() or []
            except Exception:
                clips = []
            for clip in clips:
                try:
                    clip_name = clip.GetName() or ""
                except Exception:
                    clip_name = ""
                if clip_name:
                    clip_path = f"{path} / {clip_name}"
                    entries.append({"name": clip_name, "path": clip_path,
                                    "folder": folder, "kind": "clip",
                                    "depth": depth + 1,
                                    "name_lower": clip_name.lower(),
                                    "path_lower": clip_path.lower(),
                                    "stale": is_stale})
        try:
            children = folder.GetSubFolderList() or []
        except Exception:
            children = []
        for child in children:
            walk(child, path, depth + 1)

    walk(media_pool.GetRootFolder())
    return entries


# --- Search scoring --------------------------------------------------------
# A direct port of the reference build's src/search.js, so both tools rank
# results identically. The behaviour worth keeping in mind: separators are
# flattened to spaces, so "ep3_audio" and "ep3 audio" are the same query;
# a multi-word query matches when EVERY word appears; and failing all
# that, a fuzzy subsequence match still finds "Buckingham" from "bkgm".
_BIN_SEP_RE = re.compile(r"[_\-./\\]+")
_BIN_WS_RE = re.compile(r"\s+")
_BIN_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_NEG_INF = float("-inf")


def _bin_normalize(value):
    text = str(value or "").strip().lower()
    text = _BIN_SEP_RE.sub(" ", text)
    return _BIN_WS_RE.sub(" ", text)


def _bin_compact(value):
    return _BIN_NON_ALNUM_RE.sub("", _bin_normalize(value))


def _bin_tokenize(value):
    return [token for token in _bin_normalize(value).split(" ") if token]


def _bin_fuzzy_score(needle, haystack):
    """Subsequence match: every character of `needle` must appear in
    `haystack` in order. Scores tighter runs higher. -inf when it does not
    match at all."""
    if not needle:
        return 0
    if not haystack:
        return _NEG_INF
    last_index = -1
    gaps = 0
    for char in needle:
        index = haystack.find(char, last_index + 1)
        if index == -1:
            return _NEG_INF
        if last_index != -1:
            gaps += index - last_index - 1
        last_index = index
    return max(0, 1200 - gaps * 8 - (len(haystack) - len(needle)))


def _bin_score_entry(entry, query):
    """Higher is better; -inf means no match at all."""
    if not query:
        return 1

    name = entry.get("name_lower") or _bin_normalize(entry["name"])
    path = entry.get("path_lower") or _bin_normalize(entry["path"])
    query_compact = _bin_compact(query)
    name_compact = _bin_compact(name)
    path_compact = _bin_compact(path)
    tokens = _bin_tokenize(query)

    score = _NEG_INF

    if name == query:
        score = max(score, 10000)
    if name.startswith(query):
        score = max(score, 9000 - len(name))
    if query in name:
        score = max(score, 8000 - name.find(query) * 10)
    if query in path:
        score = max(score, 6500 - path.find(query) * 4)

    if len(tokens) > 1:
        if all(token in name for token in tokens):
            score = max(score, 7600 - len(name))
        if all(token in path for token in tokens):
            score = max(score, 6200 - len(path))

    name_fuzzy = _bin_fuzzy_score(query_compact, name_compact)
    if name_fuzzy > _NEG_INF:
        score = max(score, 4200 + name_fuzzy)

    path_fuzzy = _bin_fuzzy_score(query_compact, path_compact)
    if path_fuzzy > _NEG_INF:
        score = max(score, 3000 + path_fuzzy)

    return score


def group_matches_by_hierarchy(matches):
    """Re-order ranked matches so a matching bin is followed immediately by
    its OWN matching subfolders, instead of every subfolder clumping
    together further down the list.

    Searching "temple" should read:

        TEMPLE A
          - TEMPLE A / Stalls
        TEMPLE B

    not TEMPLE A, TEMPLE B, then both sets of subfolders where you cannot
    tell which parent they belong to. The reference build shows a flat
    ranked list; this is deliberately the older Infinite Forms behaviour,
    because a location-per-bin pipeline reads far better grouped.

    Best-scoring bins still come first -- ranking decides the order of the
    GROUPS, and each group carries its own children along."""
    by_path = {entry["path"]: entry for entry in matches}

    def has_matching_ancestor(entry):
        parts = entry["path"].split(" / ")
        for cut in range(1, len(parts)):
            if " / ".join(parts[:cut]) in by_path:
                return True
        return False

    ordered = []
    emitted = set()

    def emit(entry, indent):
        if entry["path"] in emitted:
            return
        emitted.add(entry["path"])
        row = dict(entry)
        row["indent"] = indent
        ordered.append(row)
        prefix = entry["path"] + " / "
        children = [candidate for candidate in matches
                    if candidate["path"].startswith(prefix)]
        # Shallowest first, then alphabetical: a direct child pulls its own
        # subtree along before the next sibling starts.
        children.sort(key=lambda c: (c.get("depth", 0), c["path"]))
        for child in children:
            emit(child, indent + 1)

    for entry in matches:              # ranked order drives the groups
        if entry["path"] in emitted or has_matching_ancestor(entry):
            continue
        emit(entry, 0)

    # Belt and braces -- never silently drop a result.
    for entry in matches:
        if entry["path"] not in emitted:
            emit(entry, 0)

    return ordered


def search_bins(bins, query, limit=BIN_FINDER_RESULT_LIMIT):
    """Ranked matches, best first, then regrouped so subfolders sit under
    the parent they belong to. Ties go to the shallower bin, then to
    alphabetical path -- so a top-level bin beats one buried six levels
    down when they score the same."""
    normalized = _bin_normalize(query)
    scored = []
    for entry in bins:
        score = _bin_score_entry(entry, normalized)
        if score > _NEG_INF:
            scored.append((score, entry))
    scored.sort(key=lambda pair: (-pair[0], pair[1].get("depth", 0),
                                 pair[1]["path"]))
    return group_matches_by_hierarchy([entry for _score, entry
                                       in scored[:limit]])


BIN_FINDER = {"win": None, "items": None, "bins": [], "by_path": {},
              "matches": [], "tree_items": [], "selected": 0,
              "project_id": None, "indexed_at": None,
              "pinned": False, "compact": False, "shown_results": None}

BIN_FINDER_FULL_SIZE = [560, 460]
# Compact is a single row -- search box plus Expand/Pin -- and stays that
# small until you type something, at which point it grows to show the
# results and shrinks again when the query is cleared. Same behaviour as
# the reference build's 58px -> 320px window.
BIN_FINDER_COMPACT_SIZE = [560, 96]
BIN_FINDER_COMPACT_QUERY_SIZE = [560, 380]


def _bin_finder_project_id(project):
    try:
        return project.GetUniqueId()
    except Exception:
        try:
            return project.GetName()
        except Exception:
            return None


def _bin_finder_status(text):
    try:
        BIN_FINDER["items"]["BinFinderStatus"].Text = text
    except Exception:
        pass


def _bin_finder_apply_selection():
    """Push BIN_FINDER["selected"] into the tree widget so the highlight
    follows the Up/Down buttons, and scroll it into view."""
    items_list = BIN_FINDER["tree_items"]
    if not items_list:
        return
    index = max(0, min(BIN_FINDER["selected"], len(items_list) - 1))
    BIN_FINDER["selected"] = index
    item = items_list[index]
    tree = BIN_FINDER["items"]["BinTree"]
    for setter in (
        lambda: tree.SetCurrentItem(item),
        lambda: setattr(item, "Selected", True),
    ):
        try:
            setter()
        except Exception:
            pass
    try:
        tree.ScrollToItem(item)
    except Exception:
        pass


def _bin_finder_current_entry():
    """The entry to act on: whatever the tree says is current (so a mouse
    click wins), falling back to our own tracked index."""
    matches = BIN_FINDER["matches"]
    if not matches:
        return None
    try:
        item = BIN_FINDER["items"]["BinTree"].CurrentItem()
        path = item.Text[2] if item else None
        if path:
            for index, entry in enumerate(matches):
                if entry["path"] == path:
                    BIN_FINDER["selected"] = index
                    return entry
    except Exception:
        pass
    index = max(0, min(BIN_FINDER["selected"], len(matches) - 1))
    return matches[index]


def _bin_finder_move(delta):
    """Move the highlight. Anchored on the current entry first, so arrows
    continue from wherever the user last clicked."""
    if not BIN_FINDER["matches"]:
        return
    _bin_finder_current_entry()      # syncs "selected" to the tree
    BIN_FINDER["selected"] += delta
    _bin_finder_apply_selection()


def _bin_finder_wants_results():
    """Compact mode shows nothing until you type -- that is the whole
    point of it. Full mode always shows the list."""
    if not BIN_FINDER["compact"]:
        return True
    try:
        return bool((BIN_FINDER["items"]["BinQuery"].Text or "").strip())
    except Exception:
        return True


def _bin_finder_target_size():
    if not BIN_FINDER["compact"]:
        return BIN_FINDER_FULL_SIZE
    return (BIN_FINDER_COMPACT_QUERY_SIZE if _bin_finder_wants_results()
            else BIN_FINDER_COMPACT_SIZE)


def _bin_finder_resize(size):
    """Grow/shrink the open window. Resize() alone was reported as a no-op
    on this Resolve build, so the Geometry property is set as well -- one
    of the two lands on any given build, and both are harmless."""
    window = BIN_FINDER["win"]
    if not window:
        return
    try:
        window.Resize(size)
    except Exception:
        pass
    try:
        geo = window.Geometry
        window.Geometry = [geo[0], geo[1], size[0], size[1]]
    except Exception:
        pass
    try:
        window.RecalcLayout()
    except Exception:
        pass


def _bin_finder_refresh(_ev=None):
    """Re-run the search and repaint the result list. Wired to the query
    field's TextChanged, so results follow every keystroke the way the
    reference build does."""
    ditems = BIN_FINDER["items"]
    tree = ditems["BinTree"]
    query = (ditems["BinQuery"].Text or "")
    # Compact with an empty query has nothing to show, so do not even
    # search -- same as the reference build emptying its filtered list.
    matches = (search_bins(BIN_FINDER["bins"], query)
               if _bin_finder_wants_results() else [])
    BIN_FINDER["matches"] = matches
    BIN_FINDER["by_path"] = {}
    BIN_FINDER["tree_items"] = []
    try:
        tree.Clear()
    except Exception:
        pass
    for entry in matches:
        BIN_FINDER["by_path"][entry["path"]] = entry["folder"]
        if entry.get("kind") == "clip":
            ext = os.path.splitext(entry["name"])[1]
            type_label = ext.upper() if ext else "File"
        else:
            type_label = "Bin"
        if entry.get("stale"):
            type_label += " (stale)"
        # Indent children under the parent they matched beneath, so the
        # grouping is visible and not just an ordering you have to infer.
        indent = entry.get("indent", 0)
        label = (("    " * (indent - 1) + "└ " + entry["name"])
                 if indent else entry["name"])
        try:
            item = tree.NewItem()
            item.Text[0] = label
            item.Text[1] = type_label
            item.Text[2] = entry["path"]
            tree.AddTopLevelItem(item)
            BIN_FINDER["tree_items"].append(item)
        except Exception:
            pass

    # Always leave something selected, so Enter works the instant you stop
    # typing without having to click a row first.
    BIN_FINDER["selected"] = 0
    _bin_finder_apply_selection()

    # In compact mode, crossing between "empty query" and "has a query"
    # is what grows and shrinks the window. Only act on the transition --
    # resizing on every keystroke would fight the person typing.
    if _bin_finder_wants_results() != BIN_FINDER.get("shown_results"):
        _bin_finder_apply_compact()

    n_bins = sum(1 for e in BIN_FINDER["bins"] if e.get("kind") == "bin")
    n_clips = sum(1 for e in BIN_FINDER["bins"] if e.get("kind") == "clip")
    scanned = BIN_FINDER["indexed_at"]
    _bin_finder_status(
        f"{n_bins} bin(s)"
        + (f" + {n_clips} file(s)" if n_clips else "")
        + f" indexed -- {len(matches)} match(es)"
        + (f" (capped at {BIN_FINDER_RESULT_LIMIT})"
           if len(matches) == BIN_FINDER_RESULT_LIMIT else "")
        + (f" -- last scan {scanned}" if scanned else "")
    )


def _bin_finder_reindex(_ev=None):
    project, _, media_pool = get_context()
    if not media_pool:
        _bin_finder_status("No project open.")
        return
    include_clips = False
    try:
        include_clips = bool(BIN_FINDER["items"]["BinIncludeClips"].Checked)
    except Exception:
        pass
    BIN_FINDER["bins"] = index_bins(media_pool, include_clips=include_clips)
    BIN_FINDER["project_id"] = _bin_finder_project_id(project)
    BIN_FINDER["indexed_at"] = time.strftime("%H:%M", time.localtime())
    _bin_finder_refresh()


def _bin_finder_open(_ev=None):
    """Jump the Media Pool to the selected bin.

    Switches to the Edit page first when the current page has no Media Pool
    on it. Without that, opening a bin from Colour or Fairlight changed the
    pool's current folder with nothing on screen to prove it -- which is
    indistinguishable from the button doing nothing at all.

    Already on Media, Cut or Edit? Then nothing is switched -- the pool is
    right there, and yanking someone off the page they chose would be
    worse than leaving them on it."""
    project, _, media_pool = get_context()
    if not project or not media_pool:
        _bin_finder_status("No project open.")
        return

    # An index built against a different project holds folder references
    # that no longer mean anything.
    current_id = _bin_finder_project_id(project)
    if BIN_FINDER["project_id"] and current_id != BIN_FINDER["project_id"]:
        _bin_finder_status("Project changed -- re-scanning, then try again.")
        log("Bin Finder: project changed since the last scan, re-indexing.")
        _bin_finder_reindex()
        return

    entry = _bin_finder_current_entry()
    if not entry:
        _bin_finder_status("Select a result first.")
        return

    if entry.get("stale"):
        _bin_finder_status("That bin is stale in Resolve -- click Re-scan.")
        return

    folder = entry["folder"]
    path = entry["path"]

    # --- Make sure the Media Pool is visible ------------------------------
    switched_from = None
    try:
        page = (resolve.GetCurrentPage() or "").lower()
    except Exception:
        page = ""
    if page and page not in BIN_FINDER_POOL_PAGES:
        try:
            if resolve.OpenPage(BIN_FINDER_JUMP_PAGE):
                switched_from = page
        except Exception:
            pass

    try:
        ok = media_pool.SetCurrentFolder(folder)
    except Exception:
        ok = False

    if ok:
        jumped = (f" (switched from {switched_from} to"
                  f" {BIN_FINDER_JUMP_PAGE})" if switched_from else "")
        _bin_finder_status(f"Opened: {path}{jumped}")
        log(f"Bin Finder: opened {path}"
            + (f" -- switched from the {switched_from} page to"
               f" {BIN_FINDER_JUMP_PAGE}" if switched_from else ""))
        # Compact is a launcher: once it has done its job, clear the query
        # so the window collapses back to the single search row.
        if BIN_FINDER["compact"]:
            _bin_finder_clear()
    else:
        _bin_finder_status("Resolve failed to switch bins -- click Re-scan.")


def _bin_finder_clear(_ev=None):
    try:
        BIN_FINDER["items"]["BinQuery"].Text = ""
    except Exception:
        pass
    _bin_finder_refresh()


def _bin_finder_key(ev=None):
    """Qt KeyPress handling. Always active on the result list, where it
    cannot interfere with anything; optional on the search field, where
    UIManager builds differ in whether enabling the event still lets
    normal typing through (BIN_FINDER_TRY_KEY_EVENTS)."""
    key = None
    for reader in (lambda: ev["Key"], lambda: ev.get("Key"),
                   lambda: getattr(ev, "Key", None)):
        try:
            key = reader()
            if key is not None:
                break
        except Exception:
            continue
    if BIN_FINDER_DEBUG_EVENTS:
        log(f"Bin Finder: key event, Key={key!r}")
    if key == _QT_KEY_DOWN:
        _bin_finder_move(1)
    elif key == _QT_KEY_UP:
        _bin_finder_move(-1)
    elif key in (_QT_KEY_RETURN, _QT_KEY_ENTER):
        _bin_finder_open()
    elif key == _QT_KEY_ESCAPE:
        _bin_finder_clear()


def _bin_finder_open_via(source):
    """Wrap the open action with a note about what triggered it. Cheap, and
    it turns "double-click does nothing" into a one-line answer: either the
    Console shows the trigger fired and the open failed, or it shows
    nothing and the event never arrived."""
    def handler(_ev=None):
        if BIN_FINDER_DEBUG_EVENTS:
            log(f"Bin Finder: open requested via {source}.")
        _bin_finder_open()
    handler.__name__ = f"_bin_finder_open_{source.replace(' ', '_')}"
    return handler


def _bin_finder_hide(_ev=None):
    try:
        BIN_FINDER["win"].Hide()
    except Exception:
        pass


def _bin_finder_apply_compact():
    """Compact = one row: the search box plus Expand and Pin. The title,
    the Find/Re-scan buttons, the checkbox and the footer all go away, and
    the result list only appears once there is something to show -- which
    is also when the window grows.

    The search box itself is never hidden. It living inside the old
    collapsible body is exactly what made compact mode useless before."""
    compact = BIN_FINDER["compact"]
    show_results = _bin_finder_wants_results()
    for widget_id, hidden in (
        ("BinHeader", compact),
        ("BtnBinSearch", compact),
        ("BtnBinReindex", compact),
        ("BinIncludeClips", compact),
        ("BinActions", compact),
        ("BinResults", not show_results),
    ):
        try:
            BIN_FINDER["items"][widget_id].Hidden = hidden
        except Exception:
            pass
    try:
        BIN_FINDER["items"]["BtnBinCompact"].Text = ("Expand" if compact
                                                     else "Compact")
    except Exception:
        pass
    BIN_FINDER["shown_results"] = show_results
    _bin_finder_resize(_bin_finder_target_size())


def _bin_finder_toggle_compact(_ev=None):
    """Rebuild with the new geometry baked in -- creation geometry is the
    one sizing mechanism proven to work on this build, and Pin already
    relies on it.

    Entering compact clears the query, so the window opens at its small
    single-row size rather than immediately expanding. Leaving compact
    keeps whatever was typed."""
    BIN_FINDER["compact"] = not BIN_FINDER["compact"]
    query = ""
    if not BIN_FINDER["compact"]:
        try:
            query = BIN_FINDER["items"]["BinQuery"].Text or ""
        except Exception:
            pass
    BIN_FINDER["shown_results"] = None
    _bin_finder_hide()
    BIN_FINDER["win"] = None
    _bin_finder_build(query)


def _bin_finder_toggle_pin(_ev=None):
    """Always-on-top applies at creation, so pinning rebuilds the finder
    window (preserving the query text)."""
    BIN_FINDER["pinned"] = not BIN_FINDER["pinned"]
    query = ""
    try:
        query = BIN_FINDER["items"]["BinQuery"].Text or ""
    except Exception:
        pass
    _bin_finder_hide()
    BIN_FINDER["win"] = None
    _bin_finder_build(query)
    log("Bin Finder pinned on top." if BIN_FINDER["pinned"]
        else "Bin Finder unpinned.")


def _bin_finder_build(initial_query=""):
    props = {
        "ID": "BinFinderWin",
        "WindowTitle": "Bin Finder",
        "Geometry": [220, 220] + (BIN_FINDER_COMPACT_SIZE
                                  if BIN_FINDER["compact"]
                                  else BIN_FINDER_FULL_SIZE),
        "StyleSheet": PANEL_QSS,
    }
    if BIN_FINDER["pinned"]:
        props["WindowFlags"] = {"Window": True, "WindowStaysOnTopHint": True}

    query_props = {"ID": "BinQuery", "Text": initial_query,
                   "PlaceholderText": "Search bins (and files)..."}
    if BIN_FINDER_TRY_KEY_EVENTS:
        query_props["Events"] = {"KeyPress": True}

    finder = disp.AddWindow(
        props,
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    ui.HGroup({"ID": "BinHeader", "Spacing": 6, "Weight": 0}, [
                        ui.Label({"Text": "<b>Bin Finder</b>", "Weight": 1}),
                    ]),
                    # Search row: OUTSIDE anything collapsible (the search
                    # box being inside the old collapsible body is what
                    # broke compact mode), and it carries Expand + Pin so
                    # compact really is a single row.
                    ui.HGroup({"Spacing": 6, "Weight": 0}, [
                        ui.LineEdit(query_props),
                        # Kept for Full mode: if this Resolve build does
                        # not deliver TextChanged, this button is the only
                        # way left to search.
                        ui.Button({"ID": "BtnBinSearch", "Text": "Find",
                                   "Weight": 0}),
                        ui.Button({"ID": "BtnBinReindex", "Text": "Re-scan",
                                   "Weight": 0}),
                        ui.Button({"ID": "BtnBinCompact",
                                   "Text": "Expand" if BIN_FINDER["compact"]
                                           else "Compact",
                                   "Weight": 0}),
                        ui.Button({"ID": "BtnBinPin",
                                   "Text": "Unpin" if BIN_FINDER["pinned"] else "Pin",
                                   "Weight": 0}),
                    ]),
                    ui.CheckBox({"ID": "BinIncludeClips",
                                 "Text": "Include file names (slower scan --"
                                         " search '.png', '.wav' etc.)",
                                 "Checked": False, "Weight": 0}),
                    ui.VGroup({"ID": "BinResults", "Spacing": 6, "Weight": 1}, [
                        # Events must be ENABLED here, not merely handled.
                        # Registering On.BinTree.ItemDoubleClicked without
                        # this is why double-click did nothing: the signal
                        # was never delivered. KeyPress is safe to enable on
                        # a Tree (unlike on the search field) because there
                        # is no typing here to interfere with -- that is what
                        # gives Up/Down/Enter once the list has focus.
                        ui.Tree({"ID": "BinTree", "SortingEnabled": False,
                                 "AlternatingRowColors": True, "Weight": 1,
                                 "Events": {"ItemDoubleClicked": True,
                                            "ItemActivated": True,
                                            "ItemClicked": True,
                                            "CurrentItemChanged": True,
                                            "KeyPress": True}}),
                        ui.Label({"ID": "BinFinderStatus", "Text": "",
                                  "Weight": 0}),
                    ]),
                    ui.HGroup({"ID": "BinActions", "Spacing": 8, "Weight": 0}, [
                        ui.Button({"ID": "BtnBinClose", "Text": "Close"}),
                        ui.Button({"ID": "BtnBinOpen", "Text": "Open Bin"}),
                    ]),
                ],
            )
        ],
    )
    BIN_FINDER["win"] = finder
    BIN_FINDER["items"] = finder.GetItems()

    tree = BIN_FINDER["items"]["BinTree"]
    try:
        tree.ColumnCount = 3
        header = tree.NewItem()
        header.Text[0] = "Name"
        header.Text[1] = "Type"
        header.Text[2] = "Path"
        tree.SetHeaderItem(header)
        tree.ColumnWidth[0] = 160
        tree.ColumnWidth[1] = 60
    except Exception:
        pass

    # Preemptive no-op handlers for the chatty events we do NOT use, so
    # nothing reaches the dispatcher unregistered (KeyError: 'On').
    def _noop(_ev=None):
        pass
    for event_name in ("TextEdited", "EditingFinished"):
        try:
            setattr(finder.On.BinQuery, event_name, _noop)
        except Exception:
            pass
    for event_name in ("ItemSelectionChanged", "ItemChanged"):
        try:
            setattr(finder.On.BinTree, event_name, _noop)
        except Exception:
            pass

    # Clicking a row syncs our tracked selection, so Enter and the Open Bin
    # button always act on the row you can see highlighted.
    def _bin_finder_sync(_ev=None):
        _bin_finder_current_entry()
    for event_name in ("ItemClicked", "CurrentItemChanged"):
        try:
            setattr(finder.On.BinTree, event_name, guard(_bin_finder_sync))
        except Exception:
            pass

    finder.On.BtnBinPin.Clicked = guard(_bin_finder_toggle_pin)
    finder.On.BtnBinCompact.Clicked = guard(_bin_finder_toggle_compact)
    finder.On.BtnBinSearch.Clicked = guard(_bin_finder_refresh)
    finder.On.BtnBinReindex.Clicked = guard(_bin_finder_reindex)
    finder.On.BtnBinOpen.Clicked = guard(_bin_finder_open_via("Open Bin button"))
    finder.On.BtnBinClose.Clicked = guard(_bin_finder_hide)
    finder.On.BinFinderWin.Close = guard(_bin_finder_hide)

    # Toggling file-name indexing re-scans on the spot, rather than
    # silently doing nothing until Re-scan is clicked. Registering it also
    # means its Toggled event is never unhandled.
    try:
        finder.On.BinIncludeClips.Toggled = guard(_bin_finder_reindex)
    except Exception:
        pass

    # Search as you type, like the reference build -- the Find button is
    # now a fallback rather than the only way in.
    try:
        finder.On.BinQuery.TextChanged = guard(_bin_finder_refresh)
    except Exception:
        pass
    # Enter in the search box OPENS the highlighted result. It used to
    # re-run the search, which is why pressing Enter looked like it did
    # nothing -- the search had already run on the previous keystroke.
    try:
        finder.On.BinQuery.ReturnPressed = guard(
            _bin_finder_open_via("Enter in search box"))
    except Exception:
        pass
    # Double-click, plus ItemActivated (which Qt also fires on Enter).
    # These only arrive because the Tree enables them in its Events dict.
    for event_name, label in (("ItemDoubleClicked", "list double-click"),
                              ("ItemActivated", "list activate")):
        try:
            setattr(finder.On.BinTree, event_name,
                    guard(_bin_finder_open_via(label)))
        except Exception:
            pass
    # Up/Down/Enter/Esc once the list has focus -- Tab out of the search box
    # to get there. Safe to enable unconditionally on a Tree.
    try:
        finder.On.BinTree.KeyPress = guard(_bin_finder_key)
    except Exception:
        pass
    if BIN_FINDER_TRY_KEY_EVENTS:
        try:
            finder.On.BinQuery.KeyPress = guard(_bin_finder_key)
        except Exception:
            pass

    _bin_finder_reindex()
    _bin_finder_apply_compact()
    finder.Show()
    try:
        BIN_FINDER["items"]["BinQuery"].SetFocus()
    except Exception:
        pass


def on_bin_finder(ev):
    """Modeless, on the MAIN dispatcher (a nested dispatcher crashes on
    main-window events). Reopening re-indexes and reuses the window."""
    project, _, media_pool = get_context()
    if not project:
        log("No project open.")
        return
    if BIN_FINDER["win"] is not None:
        _bin_finder_reindex()
        BIN_FINDER["win"].Show()
        return
    _bin_finder_build()


# ---------------------------------------------------------------------------
# Auto-updater -- checks the GitHub repo's VERSION file at startup and,
# when it names a NEWER build than BUILD_TAG, offers a one-click self-update
# (header Update button, the launch popup, and Check for Update). The
# downloaded file is VALIDATED before anything is touched (size, full
# compile, end-of-file marker, and its BUILD_TAG matching VERSION), the old
# file is backed up alongside, the swap is atomic, and what landed is
# re-checked. Every failure offers the GitHub page instead.
# ---------------------------------------------------------------------------
UPDATE_STATE = {"available": False, "remote": "", "startup": None, "ref": None}
UPDATE_MIN_BYTES = 50000                  # same floor as the installer
UPDATE_EOF_SENTINEL = "# INFINITE-FORMS-EOF"
UPDATE_BUILD_RE = re.compile(r'^BUILD_TAG = "([^"]+)"', re.MULTILINE)


def _update_raw_url(filename, ref=None):
    """Raw URL of a repo file at `ref` -- by default the commit the version
    check resolved (see _update_resolve_ref), else the branch."""
    ref = ref or UPDATE_STATE.get("ref") or UPDATE_BRANCH
    url = f"https://raw.githubusercontent.com/{UPDATE_REPO}/{ref}/{filename}"
    if ref == UPDATE_BRANCH:
        # Branch files sit behind GitHub's ~5-minute cache; a throwaway
        # query string makes a fresh cache entry more likely, not certain.
        url += f"?nocache={int(time.time())}"
    return url


def _update_resolve_ref(timeout):
    """The commit at the tip of UPDATE_BRANCH. VERSION and the plugin file
    are then read from that one commit: a file at a commit never changes,
    whereas right after a push GitHub's raw cache serves old and new copies
    of the branch side by side for ~5 minutes (seen on release day: VERSION
    old, plugin new). Falls back to the branch name when the API can't be
    reached or is rate-limited (60 calls an hour per network)."""
    status, data = _update_get(
        f"https://api.github.com/repos/{UPDATE_REPO}/commits/{UPDATE_BRANCH}",
        timeout, {"Accept": "application/vnd.github.sha"})
    sha = data.decode("ascii", "replace").strip() if status == "ok" else ""
    return sha if re.match(r"^[0-9a-f]{40}$", sha) else UPDATE_BRANCH


def _update_get(url, timeout, headers=None):
    """GET a URL -> (status, bytes or None), status being "ok", "private"
    (HTTP 404), "certs" or "offline". Python's own HTTPS first; when that
    can't verify GitHub's certificate (a python.org Python whose
    certificates were never installed) curl gets a go, because it uses the
    system trust store like Safari does. Never raises."""
    headers = headers or {}
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return "ok", response.read()
    except urllib.error.HTTPError as err:
        # HTTPError subclasses URLError, so it has to be caught first.
        return ("private" if err.code == 404 else "offline"), None
    except urllib.error.URLError as err:
        status = ("certs" if isinstance(getattr(err, "reason", None),
                                        ssl.SSLError) else "offline")
    except ssl.SSLError:
        status = "certs"
    except Exception:
        status = "offline"
    if status == "certs":
        command = ["curl", "-fsSL", "--max-time", str(int(timeout))]
        for name, value in headers.items():
            command += ["-H", f"{name}: {value}"]
        try:
            done = subprocess.run(command + [url], capture_output=True,
                                  timeout=timeout + 5)
            if done.returncode == 0:
                return "ok", done.stdout
            if done.returncode == 22:       # curl -f: HTTP error, i.e. 404
                return "private", None
        except Exception:
            pass
    return status, None


def _build_key(tag):
    """(2026, 10, 1, 2) for "2026-10-01.2" -- or None if it isn't one."""
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})\.(\d+)$", (tag or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def _update_compare(remote):
    """"newer", "same" or "older": the repo's release against this build.
    Only "newer" is an update -- a test build that's ahead of the release
    used to be offered a "downgrade" back to it. Tags that aren't dated
    fall back to: different means newer."""
    if remote == BUILD_TAG:
        return "same"
    theirs, ours = _build_key(remote), _build_key(BUILD_TAG)
    if theirs and ours:
        return ("newer" if theirs > ours
                else "same" if theirs == ours else "older")
    return "newer"


def _update_repo_page_url():
    """The human-facing repo page -- what we tell people to go download
    from, as opposed to the raw file URLs used for fetching."""
    return f"https://github.com/{UPDATE_REPO}"


def _fetch_remote_version(timeout):
    """Read the repo's VERSION file. Returns (status, version):

        ("ok", "2026-07-31.1")  -- read it
        ("private", None)       -- HTTP 404: the repo is private, renamed,
                                   or UPDATE_REPO is wrong. GitHub returns
                                   404 rather than 403 for private repos
                                   when you are not authenticated, so this
                                   is the shape a private repo takes.
        ("certs", None)         -- TLS worked but the certificate could not
                                   be verified. On macOS this almost always
                                   means a python.org Python whose CA
                                   bundle was never installed (its
                                   "Install Certificates.command" was never
                                   run). Everything else on the machine can
                                   reach the internet fine, which makes
                                   this very easy to misread as offline.
        ("offline", None)       -- no network, DNS, timeout, anything else

    Telling these apart matters, because each has a completely different
    fix and only one of them is "check your wifi". ("certs" now only shows
    when curl couldn't get through either -- see _update_get.) Never
    raises -- an update check must not be able to break anything."""
    if not UPDATE_REPO:
        return ("offline", None)
    # Pin this check -- and any update it leads to -- to one commit.
    UPDATE_STATE["ref"] = _update_resolve_ref(timeout)
    status, data = _update_get(_update_raw_url("VERSION"), timeout)
    if status != "ok":
        return (status, None)
    return ("ok", data.decode("utf-8", "replace").strip())


def _update_result(status, remote):
    """One place that turns a check result into (log line, dialog title,
    dialog lines) -- so the button and the launch check always say exactly
    the same thing.

    PLAIN TEXT ONLY. summary_dialog puts each line in a ui.Label, and Qt
    decides plain-vs-rich per label by looking for a tag: a line carrying
    an HTML entity but no tag renders the entity literally, which is where
    the stray "&nbsp;" came from. Keep lines under ~52 characters so they
    fit the dialog without wrapping."""
    repo_url = _update_repo_page_url()

    if status == "unconfigured":
        return ("Update checking is not configured (UPDATE_REPO is empty).",
                "Check for Update",
                ["Update checking is not set up.",
                 "",
                 "UPDATE_REPO is empty near the top of the plugin",
                 "file, so there is no repo to check against."])

    if status == "private":
        return ("Repo set to private -- update checking will not work until"
                " it is made public.",
                "Repo Set To Private",
                ["Repo set to private.",
                 "",
                 repo_url,
                 "",
                 "GitHub returned 404, which is what a private repo",
                 "looks like to anyone not signed in to it.",
                 "Update checking needs the repo to be public.",
                 "",
                 "Nothing on this machine can fix it -- the repo",
                 "owner has to make it public.",
                 "",
                 "(A renamed repo, or a wrong UPDATE_REPO in the",
                 "plugin file, looks identical from out here.)"])

    if status == "certs":
        return ("HTTPS certificates are not installed for this Python, so the"
                " update check could not run.",
                "Certificates Missing",
                ["Cannot verify GitHub's certificate.",
                 "",
                 "This is not a network problem -- the rest of the",
                 "machine can reach the internet fine. The Python",
                 "Resolve uses was installed from python.org",
                 "without its root certificates.",
                 "",
                 "Fix it once:",
                 "Open the Applications folder, open the",
                 "\"Python 3.x\" folder inside it, and double-click",
                 "\"Install Certificates.command\".",
                 "",
                 "Then check again."])

    if status != "ok":
        return ("Could not reach GitHub -- this machine appears to be offline.",
                "Check for Update",
                ["Could not reach GitHub.",
                 "",
                 "Tried:",
                 repo_url,
                 "",
                 "No answer at all, so this machine is probably",
                 "offline. Check your connection and try again.",
                 "Nothing was changed."])

    if not remote:
        return ("The repo's VERSION file is empty -- nothing to compare to.",
                "Check for Update",
                ["Could not read a version from the repo.",
                 "",
                 "The VERSION file at the repo root is empty.",
                 "Whoever published the last release needs to",
                 "fill it in."])

    comparison = _update_compare(remote)
    if comparison == "same":
        return (f"Up to date -- {BUILD_TAG} is the latest build.",
                "Up To Date",
                ["You are up to date.",
                 "",
                 f"Installed build:   {BUILD_TAG}",
                 f"Latest release:    {remote}"])
    if comparison == "older":
        return (f"Up to date -- this build ({BUILD_TAG}) is newer than the"
                f" latest release ({remote}).",
                "Up To Date",
                ["You are ahead of the latest release.",
                 "",
                 f"Installed build:   {BUILD_TAG}",
                 f"Latest release:    {remote}",
                 "",
                 "This build hasn't been released yet, so there",
                 "is nothing newer to update to."])

    lines = ["A newer build is available.",
             "",
             f"You have:          {BUILD_TAG}",
             f"Latest release:    {remote}",
             "",
             "Update now downloads it from GitHub, checks it,",
             "keeps the version you have now as a .bak, and",
             "installs it -- then reopen the panel to use it.",
             "",
             "Or open the GitHub page and download it yourself:",
             repo_url]
    return (f"Update available: {remote} (this is {BUILD_TAG}).",
            "Update Available", lines)


def check_for_update():
    """Automatic check, run once at launch. Never blocks long, never raises.
    The 3-second timeout is deliberate: a slow network must not delay the
    panel opening.

    Runs before the window exists, which is fine -- log() buffers into
    LOG_LINES and build_main_panel() flushes the whole trail into the log
    box the moment it is created. The result is stashed so the panel can
    pop the same dialog the button would, once there is a window to put it
    in front of (see show_startup_update_notice)."""
    UPDATE_STATE["startup"] = None
    if not UPDATE_REPO:
        return

    status, remote = _fetch_remote_version(3)
    message, title, lines = _update_result(status, remote)

    if status == "ok" and remote and _update_compare(remote) == "newer":
        UPDATE_STATE["available"] = True
        UPDATE_STATE["remote"] = remote

    if status == "ok" and remote and _update_compare(remote) != "newer":
        # Confirm it in the panel log. No dialog -- nobody needs a popup to
        # say nothing changed -- but silence here is indistinguishable from
        # "the check never ran", which is exactly how this read before.
        log(f"Update check: {message}")
        return
    if status == "offline":
        # Transient and not actionable -- Console only, so a machine that
        # is offline on purpose is not nagged at every launch.
        print("[Infinite Forms] update check skipped (offline).")
        return

    log(f"Update check: {message}")
    UPDATE_STATE["startup"] = (status, remote, title, lines)


def show_startup_update_notice():
    """Show the launch check's result, once the main panel exists so the
    dialog has something to sit in front of -- with Update now / Open
    GitHub page buttons when they apply. Set UPDATE_STARTUP_DIALOG to False
    to keep launch findings in the log only."""
    if not UPDATE_STARTUP_DIALOG:
        return
    notice = UPDATE_STATE.get("startup")
    if not notice:
        return
    UPDATE_STATE["startup"] = None
    try:
        _update_show(*notice)
    except Exception:
        log(f"Could not show the update dialog:\n{traceback.format_exc()}")


def on_check_for_update(_ev=None):
    """Manual update check, driven by the panel's Check for Update button.
    Reports what it finds, and when a newer build exists offers to install
    it on the spot (or open the GitHub page) -- the header Update button is
    only built at launch, so this is the way in for a release published
    while the panel was open."""
    if not UPDATE_REPO:
        message, title, lines = _update_result("unconfigured", None)
        log(message)
        summary_dialog(title, lines)
        return

    log(f"Checking {UPDATE_REPO} for a newer build...")
    # A manual click can afford a longer wait than the launch check -- the
    # person is sitting there having asked for it. The panel does freeze for
    # the duration; that is the price of UIManager being single-threaded,
    # and 8s is the worst case.
    status, remote = _fetch_remote_version(8)
    message, title, lines = _update_result(status, remote)
    log(message)
    if status == "ok" and remote and _update_compare(remote) == "newer":
        # Keep the header button (if it was built) on this same release --
        # the check just pinned UPDATE_STATE["ref"] to its commit.
        UPDATE_STATE["remote"] = remote
    _update_show(status, remote, title, lines)


def _update_show(status, remote, title, lines):
    """The result dialog, with the buttons that make sense for it."""
    if status == "ok" and remote and _update_compare(remote) == "newer":
        choice = _update_choice_dialog(title, lines, [
            ("page", "Open GitHub page"), ("later", "Later"),
            ("update", "Update now")])
        if choice == "update":
            _update_run(remote)
        elif choice == "page":
            _update_open_repo_page()
        return
    if status in ("private", "offline", "certs"):
        if _update_choice_dialog(title, lines, [
                ("page", "Open GitHub page"), ("ok", "OK")]) == "page":
            _update_open_repo_page()
        return
    summary_dialog(title, lines)


def _update_choice_dialog(title, lines, choices):
    """summary_dialog with a row of buttons. choices = [(key, label)];
    returns the clicked key, or None if the window was closed. Lines are
    plain text kept short (see _update_result) -- no WordWrap, which clips."""
    dlg_disp = bmd.UIDispatcher(ui)
    result = {"choice": None}
    dlg = dlg_disp.AddWindow(
        {
            "ID": "UpdateChoiceDlg",
            "WindowTitle": title,
            "Geometry": [240, 200, 470, 100 + 22 * len(lines)],
            "StyleSheet": PANEL_QSS,
        },
        [
            ui.VGroup(
                {"Spacing": 6},
                [ui.Label({"Text": line, "Weight": 0}) for line in lines]
                + [ui.HGroup({"Spacing": 8, "Weight": 0}, [
                    ui.Button({"ID": f"BtnUpd_{key}", "Text": label})
                    for key, label in choices])],
            )
        ],
    )

    def make(key):
        def on_click(_ev=None):
            result["choice"] = key
            dlg_disp.ExitLoop()
        return on_click

    for key, _label in choices:
        getattr(dlg.On, f"BtnUpd_{key}").Clicked = make(key)
    dlg.On.UpdateChoiceDlg.Close = lambda _ev=None: dlg_disp.ExitLoop()
    hold_log_widget()
    try:
        dlg.Show()
        run_loop_resilient(dlg_disp, "update dialog")
        dlg.Hide()
    finally:
        release_log_widget()
    return result["choice"]


def _update_open_repo_page():
    """Open the repo page in the default browser -- the way to update by
    hand whenever the in-place update can't."""
    url = _update_repo_page_url()
    try:
        subprocess.Popen(["open", url])
        log(f"Opened {url} -- download the project there, then run"
            f" \"One Click Install Infinite Forms.command\".")
    except Exception:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            log(f"Open {url} in a browser to download the latest build.")


def _update_validate(source, remote):
    """None if the downloaded plugin is safe to install, else why not."""
    size = len(source.encode("utf-8"))
    if size < UPDATE_MIN_BYTES:
        return f"it's only {size} bytes -- a cut-off download"
    if not source.rstrip().endswith(UPDATE_EOF_SENTINEL):
        # A truncation can land on a statement boundary and still compile
        # -- the end-of-file marker catches exactly that.
        return "its end-of-file marker is missing -- cut off"
    try:
        compile(source, UPDATE_PLUGIN_FILENAME, "exec")
    except SyntaxError as err:
        return f"it doesn't compile (line {err.lineno})"
    except Exception:
        return "it doesn't compile"
    tag = UPDATE_BUILD_RE.search(source)
    if not tag:
        return "it has no BUILD_TAG -- not the plugin file"
    if tag.group(1) != remote:
        return (f"it's build {tag.group(1)}, not {remote} -- GitHub is still"
                f" serving the old file")
    return None


def _update_install(remote):
    """Download the release, check it, back this build up, swap it in and
    check what landed. Returns (ok, dialog lines). The new file is written
    beside the old one and swapped atomically, so a failure part-way never
    leaves a half-written plugin -- and a bad result is rolled back."""
    status, data = _update_get(_update_raw_url(UPDATE_PLUGIN_FILENAME), 30)
    if status != "ok":
        reason = {"private": "GitHub says the repo is private or gone.",
                  "certs": "GitHub's certificate couldn't be verified.",
                  }.get(status, "GitHub couldn't be reached.")
        return False, ["The download didn't work.", "", reason, "",
                       "Nothing was changed."]
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        source = ""
    problem = _update_validate(source, remote)
    if problem:
        lines = ["The download failed its checks:", ""]
        lines += textwrap.wrap(problem[0].upper() + problem[1:] + ".", 50)
        if "old file" in problem:
            lines += ["", "GitHub refreshes within a few minutes of a",
                      "release -- try again shortly."]
        return False, lines + ["", "Nothing was changed."]

    target = PLUGIN_FILE_PATH
    backup, partial = target + ".bak", target + ".new"
    try:
        with open(partial, "w", encoding="utf-8") as handle:
            handle.write(source)
        os.chmod(partial, 0o644)
        if os.path.isfile(target):
            shutil.copy2(target, backup)
        os.replace(partial, target)
    except Exception as err:
        try:
            os.remove(partial)
        except OSError:
            pass
        return False, ["Couldn't write the new version:", "",
                       str(err)[:50], "", "Nothing was changed."]
    try:
        with open(target, "r", encoding="utf-8") as handle:
            landed = handle.read()
        if _update_validate(landed, remote) is not None:
            raise ValueError("installed file failed validation")
    except Exception:
        try:
            shutil.copy2(backup, target)
        except Exception:
            pass
        return False, ["The installed file didn't check out, so the",
                       "previous version was put back.", "",
                       "Nothing was changed."]
    return True, [f"Updated to {remote}.", "",
                  "Close this panel and open it again from",
                  "Workspace > Scripts > Utility to use it.", "",
                  "The previous version is kept beside it as",
                  os.path.basename(backup) + "."]


def _update_run(remote):
    """Install the release and report how it went."""
    log(f"Downloading Infinite Forms {remote} from GitHub...")
    ok, lines = _update_install(remote)
    if not ok:
        log("Update failed: " + " ".join(line for line in lines if line))
        if _update_choice_dialog("Update Failed", lines, [
                ("page", "Open GitHub page"), ("ok", "OK")]) == "page":
            _update_open_repo_page()
        return
    UPDATE_STATE["available"] = False
    try:
        items["BtnUpdate"].Text = "Updated ✓"
    except Exception:
        pass
    log(f"Updated to {remote}. Close the panel and reopen it from"
        f" Workspace > Scripts > Utility to load it (previous version kept"
        f" as {os.path.basename(PLUGIN_FILE_PATH)}.bak).")
    if _update_choice_dialog("Updated", lines, [
            ("later", "Later"), ("close", "Close panel now")]) == "close":
        disp.ExitLoop()


def on_apply_update(_ev=None):
    """The header Update button -- only built when the launch check found a
    newer release. (It pointed at a handler that was deleted in v0.5, so it
    silently did nothing until this came back.)"""
    remote = UPDATE_STATE.get("remote")
    if not remote or not UPDATE_STATE.get("available"):
        return
    choice = _update_choice_dialog("Update Infinite Forms", [
        f"Update from {BUILD_TAG} to {remote}?", "",
        "Downloads it from GitHub, checks it, keeps the",
        "version you have now as a .bak, then installs it.", "",
        "Reopen the panel afterwards to use it."],
        [("page", "Open GitHub page"), ("cancel", "Cancel"),
         ("update", "Update now")])
    if choice == "page":
        _update_open_repo_page()
    elif choice == "update":
        _update_run(remote)
    else:
        log("Update cancelled.")


# ---------------------------------------------------------------------------
# Wire it up and run
# ---------------------------------------------------------------------------
def on_close(ev):
    disp.ExitLoop()


try:
    check_for_earlier_copy()
    check_for_update()
    build_main_panel()
    print("[Infinite Forms] showing panel")
    # After the panel exists, so the dialog has a window to sit in front of
    # and its nested dispatcher is not the only thing on screen.
    _panel_busy(True)
    try:
        show_startup_update_notice()
    finally:
        _LOG_WIDGET_HOLD["depth"] = 0
        _panel_busy(False)
    run_loop_resilient(disp, "main panel")
    try:
        win.Hide()
    except Exception:
        pass
    print("[Infinite Forms] panel closed normally")
except Exception:
    print("[Infinite Forms] STARTUP FAILED:")
    print(traceback.format_exc())

# INFINITE-FORMS-EOF
