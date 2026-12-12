# owlnotes

A meeting notetaker for macOS that owes nothing to any meeting app. It notices a call has
started by watching which processes hold the microphone, records it, transcribes it locally,
and writes a markdown note.

No bot joins your call. No meeting app is involved, or even has to be running. Nothing about
the audio leaves the machine.

```bash
uv sync
cp config.example.toml ~/.config/owlnotes/config.toml   # edit three lines
uv run owlnotes doctor                                   # check what you still need
uv run owlnotes run                                      # watch for meetings, forever
```

## The thing you came here for

**Detecting a call costs zero privacy permissions.**

Core Audio publishes a property list of which processes currently hold audio input. Reading it
is not a capture and is not gated by anything — no prompt, no entry in System Settings, nothing
to approve. So the watcher polls it forever, for free, and the expensive part (the signed,
permission-carrying recorder) starts only once there is actually something to record.

That is the whole design. Everything else follows from not having to ask.

## It survived the reason it exists

The version before this one read a meeting app's own transcript cache off disk. That worked
until the vendor moved the decryption key into an entitlement-gated keychain group that a third
party cannot read. Not deprecated, not rate-limited — unreadable, overnight, with no version to
pin and no flag to set. Every note that approach would ever have produced stopped existing.

Recording the audio yourself depends on nobody. A vendor can change their format, their pricing,
their API or their mind, and a microphone is still a microphone.

## A heartbeat is not sight

The detector runs a child process that streams microphone-holder changes. The child emits a
heartbeat so a parent can tell "nothing changed" apart from "the child died". Both looked fine
for sixteen minutes during which nothing was detected at all, because the Mac had slept: the
child lived through it, kept heartbeating, and saw nothing.

A heartbeat proves a process is alive. It does not prove it can see. Every 20 seconds the
child's word is cross-checked against a fresh one-shot read, and a wall clock that has jumped
far past the monotonic clock means the machine slept and the child is replaced. That check lives
in [unmumble](https://github.com/danielkosten/unmumble)'s `detect.py`.

The same distinction applies one layer up, to the recorder. A process that exists is not a
process that is recording: one recorder crashed 11 seconds into a 32-minute call and the
liveness check was satisfied for the remaining 31 minutes. owlnotes checks every tick that the
output file is still *growing*, not just that the process is still there, and restarts the
recorder mid-meeting if it is not.

## Speaker labels for free

The microphone and the system output are recorded to two separate files and merged into one
stereo WAV, mic hard left, system hard right. Whisper's channel-comparing diarization then
labels every segment with no diarization model, no download and no second pass.

The honest limit: the meeting app mixes all remote participants together before your Mac ever
sees them, so they arrive on one channel. **You vs the room** is the resolution this design
offers. Per-person labels for remote speakers need a real diarization model, and this is not it.

Details, and the rest of the transcript-quality work, are in
[unmumble](https://github.com/danielkosten/unmumble).

## A guessed attendee is labelled as a guess

If you run a summariser, it can usually infer who was on the call from the transcript. That
guess is kept, because it is useful, and rendered as this:

```
> Participants (guessed from the transcript, unverified): Alder Quinn, Bex Marlow
```

It never becomes the note's `attendees` field. That field is calendar fact or it is empty.

The asymmetry is the point. A wrong name in a note is silent and permanent — you read it back in
six months and believe it, and so does anything you build on top of the frontmatter. A missing
name is obvious the first time you look. Given a choice between the two failures, take the loud
one. This is the one piece of rendering owlnotes will not make configurable.

## The three repos

| Layer | Repo | What it does |
|---|---|---|
| Capture | [audiotap](https://github.com/danielkosten/audiotap) | Swift. System audio + mic to two WAVs, no kernel extension, no screen recording. |
| Transcript | [unmumble](https://github.com/danielkosten/unmumble) | Audio in, clean speaker-labelled text out. Detection, recording, merging, whisper, corrections, quality gates. |
| Notes | owlnotes | Decides when to record, and what to do with the words. |

owlnotes contains no audio code at all. It imports `detect`, `record`, `transcribe`,
`corrections` and `quality_gates` from unmumble and never reimplements any of them. If a
transcript comes back wrong, the fix belongs in unmumble; if the note is in the wrong folder or
under the wrong name, it belongs here.

## What you have to bring yourself

owlnotes downloads nothing and signs you up to nothing.

- **macOS 14.2+**, Python 3.12+, `uv`
- **[audiotap](https://github.com/danielkosten/audiotap)**, built and installed. It must be
  launched through LaunchServices, not by path, or macOS hands it silence instead of an error —
  that repo explains why at length.
- **`whisper-cli`** from [whisper.cpp](https://github.com/ggml-org/whisper.cpp), and a model.
  `brew install whisper-cpp`, then fetch `ggml-large-v3.bin`.
- **`ffmpeg` and `ffprobe`**, for the merge.
- **Strongly recommended:** a Silero VAD model in ggml form. Without it whisper writes fluent,
  correctly punctuated English over digital silence — 446 segments of it, on one measured
  recording.
- **Optional:** a summariser command. See below.
- **Optional:** a calendar provider. See below.

`owlnotes doctor` checks each of these and names the ones that are missing.

## Wiring up a calendar

owlnotes never talks to a calendar itself, because every calendar setup is somebody's own mess
of accounts, tokens and CLIs. It asks an object for the events around a recording:

```python
class CalendarProvider(Protocol):
    def find_event(self, start: datetime, end: datetime) -> CalendarEvent | None: ...
```

Fetch events however you already can — a CLI you shell out to, an API client, an `.ics` file on
disk — hand them to `owlnotes.calendar.best_event`, and return the winner.
`StaticCalendarProvider` in `owlnotes/calendar.py` is a nine-line worked example.

Ship nothing and you get `NullCalendarProvider`, which is the default. Notes are then named
after the source app and the clock, which is a perfectly usable note.

The rules inside `best_event` are worth reading before writing your own matcher, because each
one is an incident rather than theory:

- **Anything longer than five hours is skipped.** A four-day all-day entry overlaps a 71-minute
  recording by the full 71 minutes and beats the real meeting, which only overlapped by 57. The
  note then carries the wrong title and lands in the wrong folder. Calendar APIs often normalise
  all-day entries into ordinary timed events, so an "is it all-day" flag does not catch this. A
  duration cap does.
- **An event that has not started yet cannot be the one being recorded.** The note is created at
  detection time, which looks an hour forward, so the 11:30 meeting out-overlapped that window
  (1800 seconds) against the 11:00 one actually running (1740). The note was written under the
  next meeting's name while the current one was still going. "Started" allows five minutes'
  grace, because recording often begins a few seconds before the hour.
- **The best fit wins, not the most overlap.** A recording that began 12 seconds before a call
  also overlapped an all-day working block on the same calendar. Neither event had started, so
  raw overlap picked the long block and the call was filed under the block's name. The duration
  cap above already drops an all-day block, but a block of a few hours slips under it. Fit is
  overlap divided by the time the two cover together, and by fit the call wins easily. An event
  also counts as started up to 5 minutes after the recording begins.
- **A declined meeting is not a meeting.** If you declined it, or every other guest did, it is
  skipped, so a call you took in that slot is not filed under the meeting you skipped. A guest
  who has not answered still counts as coming. Set `is_self` on your own `Attendee` row (Google
  Calendar sends it as `"self": true`) or only the "every other guest declined" half applies.

## Wiring up a summariser

A summariser here is a command on your machine. It gets the rendered transcript on stdin and
writes one JSON object on stdout:

```json
{
  "suggested_title": "...",
  "participants": ["..."],
  "context": ["..."],
  "decisions": ["..."],
  "action_items": [{"title": "...", "owner": "...", "detail": "..."}]
}
```

Every key is optional. Any tool that can do that qualifies: a local model, a coding agent's
non-interactive mode, a short script against whatever provider you already pay for.

You can list several commands instead of one (`commands = [[...], [...]]`). By default they are
tried in order, and the next one runs only when the one before gave nothing usable. "Usable"
means at least one bullet of context, a decision or an action item: a command that exits cleanly
with `{}` is the common failure, not the rare one, and it moves on exactly like a crash does.

**Or race them** (`race = true`): every command starts at once and the first usable answer wins.
Measured on a 29-minute meeting, run one after the other, the summary landed 4 minutes 22
seconds after the transcript: the first engine hung for its whole time limit, the second was out
of quota, and only the third answered. Started together, the same engines had it in about 35
seconds. The price is running every engine on every meeting, which is why it is off by default.
A race gives up 30 seconds past `timeout_seconds` and the note is written without a summary.

**owlnotes must produce a usable note with no summariser at all**, and it does: a summariser
that times out, exits non-zero, writes prose instead of JSON, or is not installed costs you the
bullets and nothing else. The note is still written and still carries the whole transcript. The
summary is the nice half; the transcript is the load-bearing half.

So the transcript does not wait for it. When the note's path is already settled (you have a
shell, or the calendar matched) the note and its transcript are written first, with a line
saying the summary is on its way, and rewritten once it lands. Anything you type into the note
in between is read back and kept.

A matched calendar event always beats a suggested title, and guessed participants are dropped
entirely when a calendar identified the meeting. A suggestion only fills a gap; it never
overrides a fact.

## What a note looks like

Three files per meeting, all under your notes directory:

```
meetings/2026-01-14 - Roadmap review.md                        the note you read
meetings/transcripts/2026-01-14 - Roadmap review (transcript).md   every word
meetings/transcripts/2026-01-14 - Roadmap review.json          the segments
```

The summary note is short on purpose and links to the transcript; the transcript links back. The
JSON carries per-segment speaker and source labels for anything you want to build on top.

Frontmatter is a flat `key: value` block with inline lists — no YAML dependency, and the parser
in `note.py` reads back exactly what the writer emits, so the two halves cannot drift apart.

## The live note

A transcript arrives minutes after a call ends. Somewhere to type arrives when the call starts.
So owlnotes writes an empty shell at the **final** note path the moment it detects a meeting: a
heading and `## Notes`. You type into it during the call, and the finish pass reads that block
back verbatim — never re-wrapped, never re-ordered — into the finished note.

Three rules keep it from eating your typing:

- The shell goes at the final path, not a temporary one. A note you typed into for an hour and a
  finished note at a different path is the worst outcome available.
- An existing shell is left alone, never recreated. You may already be typing in it.
- A note that is not an owlnotes shell is never touched. A missing shell costs you somewhere to
  type; a clobbered note costs you the note.

Two things change which note a recording ends up in, and both are about the shell being wrong
rather than you:

- **A calendar match at the end beats no match at the start.** If the calendar was slow or down
  as the call began, the shell was named after the app and the clock. When the lookup at the end
  finds the meeting, the note goes under the meeting's name, your typed notes move with it, and
  the stray shell is removed. A match at the start still always beats a different match at the
  end.
- **A recording that is thrown away takes its empty shell with it.** Not every microphone grab
  is a call — a voice message sent from a browser looks exactly like one — and each used to
  leave an empty "Chrome call 18.50" note behind. One typed character keeps the shell, and the shell of
  the recording still in progress is never removed.

And the honest part: nothing here is atomic and nothing holds a lock. Anything typed between the
finish pass reading `## Notes` and writing the note lands after that read and is lost. That
window is a few seconds wide. It is accepted, not fixed.

## Things that only matter once they have bitten you

The guards in `daemon.py` each cost a real recording or a real note to learn.

**One daemon, enforced with a lock.** Startup is destructive by design: it stops every recorder
it finds and quarantines the audio, because a recorder alive at startup can only be the orphan
of a dead daemon. That reasoning holds for exactly one daemon. A second one started by accident
swept the recorder of the meeting in progress — a 110-minute recording, deleted before anyone
read it. `flock`, not a PID file: the kernel drops it when the process dies, so a crash leaves
nothing stale to block the next start.

**The note path travels with the meeting.** When a recorder dies mid-call, or a call runs past
the length cap and rolls over, the next recording inherits the note path and the source apps
rather than re-deriving them. Re-deriving means a fresh calendar lookup, which can now return a
different event, and the second half of one meeting gets filed as a different meeting.

**Finishing happens off the poll thread.** Whisper takes minutes on a long recording, and
detection must not go blind for those minutes — that is long enough to miss the next meeting
entirely. One worker thread and a FIFO queue: the loop never waits, and two finishes can still
never race on the same file.

**Queued work is drained before exiting.** A recording queued but never finished when the
process stops is lost outright; the audio is already gone. The drain is bounded, so a wedged
finish cannot hang a service manager's stop forever.

**Audio is retired, never deleted.** When the transcript is safely on disk, the tracks move to a
quarantine folder for a week. Every guard above is a judgement call that can be wrong once, and
a week's inconvenience beats a lost meeting.

**An unreadable corrections or glossary file is said out loud.** unmumble carries on without a
table it cannot read, which is right, but it made the failure invisible: a synced folder that
offloaded its files to free disk failed every read, and notes were filed with names uncorrected
and nothing on them said so. Now a file that exists but cannot be read puts a warning at the top
of the note. A file that does not exist is not flagged; `owlnotes doctor` is where to check paths.

## Finding a meeting again

```bash
uv run owlnotes find pricing --with alder --days 14
```

"The meeting with Alder last week about pricing" is the question people actually ask of a folder
of notes, and grep answers it badly: it cannot filter on who was there or when, and it ranks a
word said once in an hour of transcript the same as the meeting's title.

`find` filters on who (the calendar `attendees`, and the summariser's labelled guess, because
finding a meeting is exactly where a guess earns its keep) and on when, then ranks by where the
words appear: title first, then the people, then the note, and the verbatim transcript only when
nothing else matched. Each hit quotes the best note line and the transcript line with its
timestamp. It reads the files owlnotes already writes, needs no index, and never writes anything.

## Things deliberately left out

This was extracted from a private system that did considerably more, most of it wired to one
person's task board, chat workspace and note vault. Those parts are not here, and two of the
ideas behind them are worth more than the code was.

**Action items were reconciled against an existing board, not just extracted.** Every run asked
"is this a new item or one already tracked?" and emitted a verdict per item, with the existing
item's id when it matched. Extraction alone produces the same three action items after every
meeting in a recurring series, and a list that repeats itself is a list nobody reads. If you
build on the summariser interface, that reconciliation is the part worth building.

**A recurring check needs a way to accept a state, not only pass or fail.** An alarm that can
only say "still wrong" about something deliberately left wrong fires forever and is muted within
a week. The version that worked had a signed-off exceptions file: each accepted state written
down with a date and a reason, so the alarm stayed meaningful and the decision stayed visible.

Also dropped, with no ideas worth preserving: chat notifications, a menu bar app, resolving
attendees against personal note files, and pre-meeting prep automation.

## Notes

- Every number in this README was measured on real recordings. The recordings are not here, and
  the test fixtures are invented text with the same shape.
- The modules are independent. `note.py` will write a note from segments produced by anything;
  `calendar.best_event` will match events from any source.
- Extracted from a larger private system, so the commit history starts here. Treat it as a
  working reference rather than a supported product.

MIT.
