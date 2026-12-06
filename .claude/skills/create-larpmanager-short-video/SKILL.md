---
name: create-larpmanager-short-video
description: Use when creating, re-recording or fixing the short vertical LarpManager videos for social feeds (Reddit, Facebook, Instagram, Shorts). Covers the 4:5 phone-layout recording, hook-first structure, demo data that makes a feature look non-trivial, vertical-only pitfalls, reviewing and posting. Builds on the guide video tooling.
---

# Creating LarpManager Short Videos

## What a Short Is

A 35 to 60 second vertical video showing one feature in the phone layout of the site, meant to stop a viewer scrolling a social feed. No voice: music, a large headline (`hook`) and short captions. English only.

Shorts reuse the whole guide video tooling. **Load the `create-larpmanager-guide-video` skill too**: its director calls, rules, rendering, review steps, music and pitfalls all apply. This skill covers only what differs.

| Short | Storyboard | Shows |
|---|---|---|
| `abilities_short` | `abilities_short_storyboard.py` | Player buys abilities and the next unlocks, sheet stat changes, organizer creates an ability with prerequisite and requirement |
| `assign_short` | `assign_short_storyboard.py` | Player ranks characters, organizer runs casting (not everyone gets a first pick), blocks a pairing and re-runs, player sees the assigned character |
| `creation_short` | `creation_short_storyboard.py` | Player writes and proposes a character, organizer approves it and adds a new field, approved field locks while the new one is filled |

Shorts have no guide page and do not go in `guide.yaml`.

## Format

- `VERTICAL = True` in the storyboard. The page is recorded at **1080x1350 (4:5)**: the tallest shape Reddit, Facebook and Instagram feeds show uncropped. 9:16 gets cropped or letterboxed in feeds and shows as a narrow strip on desktop.
- The page is 540 CSS pixels wide (`VERTICAL_UI_SCALE = 2.0` in `conftest.py`), under the mobile breakpoint, so the real phone layout renders. Chrome windows cannot be narrower than 500, so a narrower layout gets its right edge cut off.
- `guide_video.sh` reads the flag and sizes the virtual screen. `compose.py` skips the title, recap and chapters for vertical timelines, and keeps the outro card.
- Reels and Shorts proper are 9:16 (1080x1920). There is no render for that yet: if needed, add it as a separate size, do not stretch 4:5.

## Structure

Viewers decide in the first 2 seconds. Lessons from the existing shorts:

1. **Open on the payoff, already on its page.** Build all data through the ORM before `start()`, log in and `goto` the page of the payoff, then `director.hook(...)`. No event creation, no feature activation, no configuration on camera.
2. **Player first, organizer second.** The player view is the emotional part (my character levels up, I get my character); the organizer part answers "how hard is it to run". End back on the player with the proof.
3. **Three acts, one `hook` each**, worded as a promise, not a feature name: "Your players level up their own characters", "One click casts everyone", "You stay in control". `say` captions go between hooks, one idea each.
4. **Switch user off camera.** `with director.off_camera(): login_as(director, login_orga, path)()`, then a new `hook` announces the switch. No `play_as` cards: they cost seconds.
5. **Show the feature is not trivial.** Demo data must create real choices and trade-offs:
   - Abilities: affordable abilities left unbought, a prerequisite chain, a requirement on a class.
   - Casting: six players competing for seven characters, so some get their second or third pick, and blocking one pairing moves three players. Design such data with a brute-force script (see below), never by guessing.
   - Character creation: show a field locking after approval and a new field added later.
6. **End with proof** (`expect` then `spotlight`) on the player side, then the outro.
7. Keep `PACE` around 0.8. Use `fill` for anything already shown once.

### Designing deterministic data

When a feature optimizes or ranks (casting, matchmaking), write a throwaway script in the scratchpad that reproduces the cost model of the app and brute-forces random inputs until:

- the optimal result is unique (no ties, so the recording is deterministic);
- the result is visibly non-trivial (some players do not get their first choice);
- a follow-up action (blocking a pairing) also has a unique, different optimum.

Then assert the full expected result in the storyboard. For casting, the cost is `[1, 2, 4, 8, ...][rank] * ticket priority` (`casting.js`, `exec_assigner`).

## Vertical Pitfalls

| Symptom | Cause | Handling |
|---|---|---|
| Right edge of the page cut off | Chrome minimum window width is 500 | Page is 540 wide via `VERTICAL_UI_SCALE`; keep the ratio if changing sizes |
| Caption covers the button being clicked | Vertical captions sit higher, above the bottom bar | `VERTICAL_CAPTION_SAFE_AREA` centers low targets before clicking |
| Caption covers a Confirm inside a modal | The modal is fixed, it cannot scroll | Set the caption with `hook` (top of the frame) right before `save_modal` |
| Sidebar link not clickable | The sidebar is behind the menu button of the bottom bar | `open_menu` and `login_as` open it first (`open_mobile_menu`) |
| A link on the page is ignored for the sidebar | Habit from landscape storyboards | Prefer what the phone page offers: the "Create your character" link, the `a.reg-action-link` banner |
| List shows the old state right after a modal save | The list redraws ~300ms after the modal closes, and the next cut catches the stale frame | `expect` the new state (heading, row) and `spotlight` it before moving on |
| Wide table runs off the right side | Normal phone behaviour: tables scroll sideways | Accept it, or show fewer columns. If a column is useless, fix the app rather than hiding it in the recording |
| A low button gets hidden by the bottom bar | Fixed bottom bar of the phone layout | Pinned buttons go above `#menu-mobile` (see `.ability-top-row` rules in `09-widgets.css`) |

Do not inject CSS or scripts to hide things in a recording: the video then shows a page no user sees. If the phone layout looks wrong, it looks wrong to players too: fix it in the app, add a test, and list it as an app change. Shorts so far found a casting algorithm that ignored preference order, a Priority column shown when useless, and an abilities Confirm button that needed pinning on phones.

## Rendering and Review

```bash
./scripts/guide_video.sh assign_short
```

About 1 to 2 minutes; output in `.guide_videos/output/<slug>/`. Run shorts one at a time. A full contact sheet is the quickest first check:

```bash
ffmpeg -y -v error -i .guide_videos/output/<slug>/guide.mp4 \
  -vf "fps=1/2,scale=270:-1,tile=8x4" -frames:v 1 <scratchpad>/sheet.png
```

Then `fps=1` or `fps=2` around each click and user switch. On top of the guide checklist, check that:

- the hook is readable in the first frame and the first real UI is on screen at 0 seconds;
- nothing is cut at the right edge;
- no caption covers a clicked button, including in modals;
- the final proof is on the player side and fully in frame;
- the length is 35 to 60 seconds.

Ask the user to watch every render: pacing and music cannot be judged from frames.

## Posting

Posting is public: the user does it, or explicitly approves it.

- **Upload the video natively**, never as a YouTube link: feeds autoplay native video muted, and the captions are burned in for that.
- **Title:** the problem it solves, not the product, e.g. "How we cast 40 players to characters without a spreadsheet war".
- **First comment by the poster:** two or three lines of context, the link to larpmanager.com, a note that it is open source, and a request for feedback.
- **Reddit:** r/larp first; read each subreddit's self-promotion rules. One short a week, not all at once.
- **Facebook and Instagram:** 4:5 is the recommended feed format. Reels need 9:16.
- `description.txt` holds the music credit: include it in the post or first comment (CC BY 4.0).
