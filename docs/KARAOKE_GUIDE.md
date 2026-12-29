# Karaoke guide

How to get from a song you own to a singer on the mic, using what is built today. The original design, with the reasoning behind it, is in [KARAOKE_MODE_DESIGN.md](KARAOKE_MODE_DESIGN.md); where the two differ, this guide is right. Page numbers are from the SP-404A Reference Manual in [`docs/hardware/`](hardware/).

There are two ways to run a night, and they work together:

| | Songs on the 404 | The deck |
|---|---|---|
| What plays the song | The SP-404A, from its pads | A PC running mpv |
| Lyrics on screen | No (print the songbook, use lyric sheets or a phone) | Yes, with an optional music video on a second screen |
| Key shift, guide vocal | No | Yes |
| Drops | You play them | You play them, or the drop sheet fires them on time |
| Needs at the party | The sampler, the card, a mixer | The PC, mpv, a USB-MIDI cable to the 404 |

## 1. Prep the songs

Open the web UI and press the karaoke button in the header. Then either:

- pick a **Plex playlist** and press **Prep**, or search for one song to add;
- or choose an audio file, type the artist and title (the lyrics lookup needs them), and press **Prep file**.

Prep takes the vocal out, finds the tempo, key and first beat, looks up the lyrics, finds the choruses, and drafts a drop sheet. One batch runs at a time. If a job fails, its error shows in the same place as its progress.

The separator menu defaults to whatever the machine has. `demucs clean` is slower and cleaner than `demucs fast`; `karaoke-gen` also keeps a mix with the backing vocals in. Tick **videos** to fetch a music video for the deck's second screen.

From a terminal:

```bash
python scripts/karaoke_prep.py --playlist Karaoke
python scripts/karaoke_prep.py --file song.flac --artist "Artist" --title "Title"
python scripts/karaoke_prep.py --playlist Karaoke --refresh   # lyrics and drops again, keep the stems
python scripts/karaoke_prep.py --list
```

Songs live in `SP404_KARAOKE_DIR` (by default a `Karaoke` folder beside the sample library), one folder each, outside the library so that a four-minute instrumental never turns up in a Fetch.

## 2. Check each song

Pick a song in the list and play it.

- **Lyrics chip:** "none" means instrumental only.
- **Guide** slider: brings the original singer back in, to check the timing.
- **Backing vocals** box: on is the mix with backing vocals, off is the dry one. The choice is saved and is the mix that goes on the card. It only appears when the song has both.
- **Drop sheet:** while the song plays, keys `1`–`9` `0` `-` `=` drop pads 1–12 at the playhead. **Snap to bar** tidies them, **Save** locks the sheet so a later prep won't overwrite it, **Redraft** throws your edits away.
- **Refresh** redoes the analysis, lyrics and drops. **Re-split** redoes the vocal removal too.

Do this before you build the card: the hook, the last chorus and the loop are cut from the song's beat grid and choruses, so a wrong tempo there is a wrong cut on the pads.

## 3. Put the songs on the 404

Press **Songs on the 404**, tick the songs in the order you want them, choose the first bank and a layout, read the note about what will be replaced, and press **Build**.

**Row of 4 pads per song** (three songs to a bank):

| Pad in the row | What it plays | How it behaves |
|---|---|---|
| 1st | The whole song | Press to start, press again to stop |
| 2nd | The last chorus to the end, with a bar of run-in | The way back in after a breakdown |
| 3rd | The original singer's hook | One shot |
| 4th | A 4-bar loop of the instrumental | Loops until you press it again |

**One pad per song** fits twelve songs in a bank.

Good to know:

- Songs go on banks C to J.
- Building again replaces the songs already on the card. Everything else stays. Your bank setup is copied to `bank_config.yaml.bak-karaoke-…` first, and if a song won't convert, nothing changes.
- Song pads are **stereo**. The SP-404A plays 6 stereo or 12 mono samples at once (p. 11), so a song, its loop and a few drops fit comfortably.
- Song pads keep their own tempo and never stretch to match a pattern. Tempo-synced effects follow the longest sample they are applied to, unless a pattern is running (p. 44), so a delay on the song pad echoes in time with the song.

From a terminal:

```bash
python scripts/karaoke_card.py --bank C --strips --replace --songs "Artist - Title" "Artist - Title"
```

### Keeping and freeing song pads

`bank_config.yaml` records each one like this:

```yaml
1: SONG Artist - Title | song | 152.0 bpm
2: SONG Artist - Title | last chorus | 152.0 bpm
3: SONG Artist - Title | hook vocal | 152.0 bpm
4: SONG Artist - Title | loop | 152.0 bpm
```

Fetch, the pad-settings rebuild and **Load Karaoke Set** all leave those pads alone. To take a pad back, type a normal description over it, load a preset into the bank, or assign a sample to it.

Songs put on a card before this was added have no record in the config, so nothing protects them. Build them once more.

## 4. Fill the other banks and export

1. **Load Karaoke Set** puts crowd drops in A, Weapons Cache in B, and Karaoke Metal plus banks that suit your songs in the rest. It skips any bank that holds songs.
2. **Fetch All** finds samples for those banks.
3. **Export to SD** writes the card. It refuses while a fetch or a card build is running.
4. Open the **Songbook** (in the Songs on the 404 window) and print it: every song on the card by artist, with its pads, key, BPM and length.

Turn the sampler **off** before you put the card in or take it out (p. 10).

## 5. Set the 404 up for the night

| Setting | How | Why |
|---|---|---|
| Auto Off: `oFF` | Hold **BANK A/F** while turning on, CTRL 3, REC (p. 9) | The other setting switches the sampler off after four idle hours |
| Effect Limit: `L.on` | **SHIFT + 8**, CTRL 3, REC (p. 42) | Stops an effect howling through a loud PA |
| Protect the song banks | Select the bank, **SHIFT + REMAIN**, REC (p. 38) | Nobody can delete or record over a song mid-party |
| MIDI Sync: `tnP` | **SHIFT + 10**, CTRL 3, REC (p. 47) | Deck only: tempo follows the song, patterns never start by themselves |

**Mics.** The effect is global on the 404, and one output carries everything it plays. So:

- Mic 1 straight into the mixer, dry.
- Mic 2 into the 404's **MIC IN**, with **MIC** and **EXT SOURCE** both lit. To put an effect on the voice and not on the song, hold **REMAIN** and choose the EXT SOURCE pad, then press the effect (p. 13, 24).
- Mic 2 and the drops share a fader on the mixer.

**If something goes wrong:** press **CANCEL four times quickly** to stop every sound (p. 12). **SHIFT + TAP TEMPO** pauses, and the same again carries on. If a mic howls, turn it away from the speakers before you turn anything else.

## 6. Run the deck

The deck plays the prepped songs from a PC with lyrics on screen, and keeps the 404 in time over MIDI. Mirror the songs folder to the PC beforehand so the party doesn't depend on the network. Then, on that PC:

```powershell
winget install shinchiro.mpv
py -m pip install -r deck\requirements.txt
py deck\karaoke_deck.py --list-ports
py deck\karaoke_deck.py --root D:\Karaoke\Songs --midi "USB Midi" --base-ch 1
```

`--dry-run` prints the MIDI it would send, for a rehearsal without the sampler. `--screen 1 --video-screen 2` puts lyrics on one display and the music video, or a visual, on the other. `--base-ch` must match the 404's own setting (**SHIFT + 9**).

| Key | Does |
|---|---|
| Numpad `1`–`9`, `0`, `/`, `*` | Pads 1–12 of the selected bank |
| Numpad `+` `-` | Next or previous bank |
| `]` `[` | Key up or down a semitone |
| `g` | Guide vocal: off, quiet, louder |
| `d` | Drop sheet on or off |
| `m` | Mutes mic 2 between singers (toggles EXT SOURCE) |
| `n` `q` | Next song, quit |

The 404 only listens on MIDI: it accepts notes, clock and start/stop, and sends nothing back (p. 48). The deck can fire pads and set the tempo, but it cannot turn an effect on or off.

## Not built yet

From the design: recording takes and feeding them to the library, drop sheets written by the language model (today's are drafted from the song's structure), and a scored game mode.
