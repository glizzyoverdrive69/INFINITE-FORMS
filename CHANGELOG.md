# Changelog

Newest build at the top. The build number is the `BUILD_TAG` in the plugin and the `VERSION` file.

## 2026-12-14.1

- **New: Sort Old Footage.** Asks "Photographer & Shoot Date?" with a dropdown of every photographer folder (TM - NAME YEAR) found in RAW-MEDIA, newest first. Every photographer folder that isn't the chosen shoot moves to RAW-MEDIA / ZZZ_OLD FOOTAGE, inside a copy of the location folders it came from, so a location shot by Brendan 2023 and Thad 2026 keeps Thad where it is and gets a matching location under ZZZ_OLD FOOTAGE for Brendan. Folders move whole with their clips.
- **Sort Old Footage:** "Keep Modern Shoots" also keeps every shoot from 2024 onwards. Only shoots from before 2024 move.
- **Sort Old Footage:** empty folders under RAW-MEDIA are deleted afterwards, including locations left empty by the move. A folder is only deleted when it holds no clips, timelines or folders.
- **Sort Old Footage:** small spelling differences in folder names ("TM-BRENDAN 2023", "TM - Brendan 2023") count as the same shoot. Folders that start with TM - but have no year, and locations with clips but no photographer folder, are left alone and listed in the report (Create Photographer Folders can fix the second kind). Running it again merges into the existing ZZZ_OLD FOOTAGE folders instead of making duplicates. Uses RAW-FILES if there is no RAW-MEDIA folder.

## 2026-12-07.15

- **Script to Subtitles:** every caption now stays on screen for one second after its last word is spoken, then goes. If the next caption starts inside that second, it takes over at its own start, so a hold never overlaps or delays the caption after it. Caption text, line breaks and start times are unchanged; only the end times move.

## 2026-12-07.14

- **Script to Subtitles:** scripts with more than one draft of the VO side by side (English, pt-BR V2, pt-BR V3) now give captions from the one draft that was voiced. Before, words from both drafts were mixed in: doubled phrases, captions that flashed by, a stretch with no captions, and a match figure over 100%. The report says when a script was like this and how many lines of the other draft were set aside.
- **Script to Subtitles:** hashtags, column headers repeated on every page and section labels such as "SEGMENT 3" no longer turn up in captions.
- **Script to Subtitles:** putting captions on the timeline is reworked around what Resolve actually does: it adds an imported .srt after the captions a timeline already has, and adds nothing while a subtitle track is locked. With "Clear any subtitles already on each timeline" ticked, the old subtitle tracks are now removed first, nothing is locked, and the captions go onto the empty timeline. Where they landed is still checked to the frame.
- **Script to Subtitles:** if the new captions still don't land after the old ones were cleared, the old ones are saved as .srt files next to the new one, so nothing is lost.
- **Script to Subtitles:** with "Clear" unticked and subtitles already on the timeline, Resolve can only add the new ones late. They are taken off again and the report says to tick "Clear" or drag the .srt in.
- **Script to Subtitles:** the report now says what Resolve answered on each attempt to place the captions. Imported .srt clips are filed in the "Script to Subtitles" bin once the whole run is over, not in the middle of it.

## 2026-12-07.13

- **Script to Subtitles:** new "Caption lines" choice. "Two lines" is how it worked before. "One line, up to 58 characters" makes every caption a single line of 58 characters or fewer. "One line up to 58, two lines when longer" keeps a caption on one line when it fits in 58 and wraps the rest onto two lines at the longest-line setting.
- **Panel:** the buttons grey out and the footer says BUSY while a tool is running or has one of its windows open. Clicks on the panel go nowhere while that is the case, and with a window sitting behind Resolve it looked like the panel had died.
- **Panel:** if an earlier copy of the panel is still running when you launch it, the log says so and any window that copy left open is brought to the front.
- **Panel:** each button click is noted in Workspace > Console (click / done), and a tool that fails part-way can no longer leave the log silent for everything after it.

## 2026-12-07.12

- **Script to Subtitles:** fixed captions not going onto the timeline at all (build .11 made the .srt files but left every timeline empty). The .srt is imported the way it was when placing worked, and if Resolve doesn't take the captions first go there are now three more ways of asking, each one checked.
- **Script to Subtitles:** captions are only counted as placed when they land where they belong. If they land anywhere else they are taken off again and the report says so.
- **Script to Subtitles:** "Clear any subtitles already on each timeline" now clears them only after the new captions are on the timeline. If placing fails, what was there stays.
- The report says which way of placing worked, or what each attempt did if none did.

## 2026-12-07.11

- **Script to Subtitles:** new tick box, on by default: "Clear any subtitles already on each timeline". It removes every subtitle track on the timeline and leaves just the new captions, so there's nothing to delete by hand before a rerun. The old ones only go once the new captions have been made, so a run that fails leaves the timeline as it was. Untick it to keep existing subtitle tracks.

## 2026-12-07.10

Two bugs that only showed up when a timeline was run a second time:

- **Script to Subtitles:** a rerun put the OLD captions back on the timeline (old wording, old dashes) even though the new .srt on disk was right. Resolve remembers the first .srt it imports from a given file path, and the tool was reusing the same path every run. Each run now imports a fresh copy, filed in a "Script to Subtitles" bin.
- **Script to Subtitles:** captions already sitting on a timeline could get mixed into what Resolve "heard", which showed up as a low match percentage and a long list of "the VO says ... but the script doesn't". Existing subtitle tracks are now locked while it works, and only Resolve's own working captions are read.

Also:

- The tool's subtitle track from an earlier run is replaced by the new one, so reruns don't stack up. Subtitle tracks it didn't make are never touched, and the report says when one is there.
- If the captions don't land on the timeline first go, it tries once more before giving up.
- The report lists each timeline's subtitle tracks before and after, and what Resolve did while listening.

## 2026-12-07.9

- **Script to Subtitles:** "Add a folder" now looks through every subfolder. Pick the city's folder (Seattle) and it finds the scripts in Best Neighborhoods, Best Views and Photo Spots and so on, then pairs each with its timeline.
- **Script to Subtitles:** the folder names count toward the match, so a file with a vague name still finds its timeline, and scripts kept in EN / PT folders get the right language.
- **Script to Subtitles:** a script is never put on another city's timeline, however alike the rest of the name is (Tokyo "Best Neighborhoods" will not land on the Seattle one). Short city tags in timeline names are understood: NYC, FTL, GC, LV, EDI and the like.
- **Script to Subtitles:** if a folder holds two copies of a script, the one changed most recently is used.

## 2026-12-07.8

Tightened up after running the full set of Seattle scripts (Best Neighborhoods and What to Do in One Day, EN and pt-BR) through it:

- **Script to Subtitles:** an English source line that is mostly place names ("From Pike Place Market and the Space Needle to...") can no longer be mistaken for the Portuguese line that starts the same way.
- **Script to Subtitles:** when Resolve mishears most of a short phrase, a stray "de" or "the" no longer drags that caption's start late.

## 2026-12-07.7

Three fixes from the first Portuguese run (Seattle Best Views, pt-BR):

- **Script to Subtitles:** a couple of English words could slip into a Portuguese caption where a table row in the script runs over a page ("...em direção ao Downtown Seattle." then "Central Waterfront." on its own). Fixed.
- **Script to Subtitles:** a caption could run past the end of a sentence into the next section ("...o mesmo quadro. Os prédios do Downtown..."). A sentence end always ends the caption again.
- **Script to Subtitles:** line breaks know the small Portuguese words (que, para, à, mais, com...) and avoid ending a line on them.

## 2026-12-07.6

- **Script to Subtitles:** scripts are matched to the `-MASTER` timeline when there is one, ahead of the V2 / V3 working cuts. A script with no language in its name is treated as the English one.
- **Script to Subtitles:** the subtitle track the captions land on is now named "Script to Subtitles" plus the time, and the report says which track it is and whether an older subtitle track was already there. Running it twice on a timeline no longer leaves you guessing which captions are the new ones.
- **Script to Subtitles:** every kind of long dash (em dash, en dash used as one, a typed "--") comes out as a comma. Hyphens and number ranges like 8-10 are left alone.
- **Script to Subtitles:** if the captions can't be put on a timeline, the report says what Resolve did instead of just "couldn't be placed".
- **Script to Subtitles:** the Language column in the queue is wide enough to read.

## 2026-12-07.5

- **Script to Subtitles:** checks each timeline for drop-frame or not, and its real frame rate, before working out times. Old non-drop projects and newer drop-frame ones give the same .srt times for the same VO. The report shows what it found for each timeline (frame rate, drop-frame or not, start timecode, first caption time).

## 2026-12-07.4

- **Script to Subtitles:** an em dash in the script comes out as a comma in the captions ("a colorful, and slightly gross, mosaic").
- **Script to Subtitles:** fixed .srt times being 3.6 seconds late on 29.97 and 23.976 timelines that aren't drop-frame. The first frame of a 01:00:00:00 timeline is now 01:00:00,000 in the file, whatever the frame rate. The captions put on the timeline were never affected.

## 2026-12-07.3

- **Script to Subtitles:** if Resolve gets nothing from the VO track on its own, it now listens again to the timeline as it plays (the full mix) and says so in the report. Good for master timelines where the VO track is a leftover.
- **Script to Subtitles:** a timeline that gives no captions now fails in a minute or two instead of sitting there for 20 minutes, and the report says what Resolve did.
- **Script to Subtitles:** makes sure each timeline is actually open on the Edit page before transcribing it.
- **Script to Subtitles:** cleaning up Resolve's temporary captions can no longer touch a subtitle track that was already on the timeline.
- **Script to Subtitles:** the last word or two of a sentence no longer go missing when Resolve doesn't hear them ("...another fun and unusual photo stop.").
- **Script to Subtitles:** line breaks favour a comma a bit more, and a typed ".." in the script comes out as ".".

## 2026-12-07.2

- **Script to Subtitles:** works with the translation scripts that have the English source in a column next to the pt-BR. It goes by what Resolve hears, so only the language being voiced ends up in the captions. The other column, the translation notes and any lines that were cut from the VO are left out.
- **Script to Subtitles:** `BRpt` in a script name is read as Portuguese, and a script with no language in its name goes to the EN timeline before the PT one.
- **Script to Subtitles:** if the VO says something that isn't in the script, the report now lists when and what was heard, because there's no caption there.
- **Script to Subtitles:** fixed a caption starting early or late when Resolve misses the first or last word of a sentence, or mishears the words either side of a pause.
- **Script to Subtitles:** a hyphenated word that wraps over a line in the PDF ("laid-back") keeps its hyphen.

## 2026-12-07.1

- **Script to Subtitles:** fixed PDF scripts failing with "'ascii' codec can't decode byte" as soon as the script had a curly quote or an accent in it (so, every script). Same fix for picking scripts out of a folder with an accent in its name.
- **Script to Subtitles:** if Resolve won't hand over the timelines' modified dates, the log now shows what it answered, the list is labelled "newest created first", and any timelines that do have a date still go to the top.

## 2026-12-06.3

- **Script to Subtitles:** two-line captions can now have the longer line on top when that lets the line break at a comma. Everything else stays bottom-heavy.

## 2026-12-06.2

### New

- **Script to Subtitles.** Give it the script (PDF, .docx or .txt) and it times the captions against the VO track that's already on the timeline, then saves an .srt named after the timeline. Resolve's own transcription does the listening and the script supplies the words, so spelling and place names come out the way the writer wrote them. Headings, shot notes and anything else that isn't spoken gets left out and listed in the report so you can check it.
  - Queue up to 6 videos in one go. Add all the scripts at once (or point it at a folder) and each one is paired with its timeline by name. Timelines are listed most recently changed first.
  - Reads the language (EN, PT, plus ES, FR, DE, IT, NL) from the timeline or script name, so each video is transcribed in the right language. You can change it per row.
  - Two lines max, bottom-heavy, one line when it fits. Line length 32, 37 or 42 characters.
  - Finds the HUMAN VO track by itself, or you can pick the track number.
  - .srt times can follow the timeline timecode (same as Resolve's own export) or start from zero.
  - Can also drop the captions onto each timeline.
- **Writer's Reel Layout.** Builds the writer's reel from a destination's sorted bins. Full-length clips, grouped by theme and POI in shoot-notes order, a gap between groups (15, 30 or 60 seconds), timeline named after the city.
- **Export Stems.** Pick a timeline and a folder. It solos each audio track in turn and renders it as its own MP3 or WAV, named after the track. Mutes and render settings go back to how they were.

### Removed

- **Mid/Short Form Assembly** (Lisa / Maggie) is gone. We don't use it anymore and something else will replace it down the track.

### Other

- Panel is a little shorter now there's one less button.
- README, install guide and the installer's messages are up to date with the current tool list.

## 2026-10-09.2 and earlier

See the commit history.
