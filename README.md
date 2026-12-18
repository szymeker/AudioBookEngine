# AudiobookEngine

A planned local audiobook production tool with a browser studio and a command-line interface. Create and edit scenes, audition voices, mix effects and music, and export finished audio without ChatGPT. With local recordings, the entire workflow works offline.

Track work in the [task checklist](TASKS.md). The demo renders offline using four bundled synthetic WAVs.

See the [implementation plan](IMPLEMENTATION_PLAN.md) for design and acceptance criteria. Step 10 covers the [web studio](IMPLEMENTATION_PLAN.md#8-web-studio). The plan also defines the controls for optional paid synthesis and the listening tests for *Funiu, a dlaczego?* The [demo script](docs/examples/production.yaml) is the input for the first offline test.

## Install and check the CLI

Install Python 3.11 or later, `uv`, and FFmpeg. On macOS with Homebrew, `brew install uv ffmpeg` installs `uv`, `ffmpeg`, and `ffprobe`.

From the engine directory, install the locked dependencies and display CLI help.

```bash
uv sync --locked
./audiobook --help
```

In your content workspace, create a `project.yaml` containing a YAML mapping. `episodes: {}` is sufficient for the bootstrap check. Run `doctor` to check the manifest, both executables, and 24-bit PCM and MP3 codec support. A failed check exits with status 1. The check runs locally without an API key.

```bash
./audiobook --project "$HOME/Documents/ChatGPT/Audiobooki/project.yaml" doctor
export AUDIOBOOK_PROJECT="$HOME/Documents/ChatGPT/Audiobooki/project.yaml"
./audiobook doctor
```

`--project` takes precedence over `AUDIOBOOK_PROJECT`. Either accepts a manifest or a workspace directory containing `project.yaml`. From another directory, invoke the launcher by its absolute path. Relative project selections resolve from the calling directory, and relative media paths resolve from the manifest directory.

## Compile a script

```bash
./audiobook --project docs/examples validate DEMO
```

The command reads [the project manifest](docs/examples/project.yaml) and [the production script](docs/examples/production.yaml), then writes `output/plan.json` and `output/reading-copy.txt` under the episode directory. The plan includes the ordered events, resolved references, source locations, SHA-256 hashes of the authoring inputs and a list of dialogue IDs that need takes. This step checks effect IDs against the asset registry. The preview step reads and verifies the referenced WAVs.

Use the demo manifest as a template. Each `episodes` entry maps an episode ID to a directory with `production.yaml` and, when available, the approved `source.md`. Declare cast members with a display `name` and optional `voice`, emotion presets with an optional `instruction`, and assets with a project-relative `path`. Register scene environments in the optional `environments` list, which defaults to `[studio]`.

In version 1, every scene has an `id`, `environment` and ordered `events`. Each event has an explicit ID unique within the episode. Keep it when editing or moving the event. Dialogue requires `character`, `emotion` and `text`. An effect requires `asset` and `mode` (`sequential` or `overlay`) and can provide a positive `duration_ms` as a length target. Dialogue and effects support `delay_ms` and `gain_db`. Dialogue and sequential effects support `pause_after_ms`. Pauses require a positive `duration_ms`. YAML timing fields use integer milliseconds.

### Import approved Markdown

Put the approved Markdown in the episode directory as `source.md` and register the cast, the `neutral` emotion preset and referenced effects in the project manifest. Select the episode and, if needed, an inclusive line range.

```bash
./audiobook --project /path/to/workspace import-markdown PROLOGUE --title "Zdjęcie dla babci"
./audiobook --project /path/to/workspace validate PROLOGUE
```

- Start each speech paragraph with a bold label such as `**Tata:**` or `**Tata**:` matching a cast ID or display name. Keep the verses of a song on consecutive lines within that paragraph. Give each new stanza paragraph its own speaker label.
- Put timed cues on their own lines. Use `[pauza 0,3 s]`, `[pauza 300 ms]`, `[SFX: footsteps]` or `[SFX: footsteps overlay]`. Other bracketed directions are kept with source locations for review and omitted from speech. Escape literal brackets as `\[` and `\]`.
- Headings, blockquotes, HTML comments and sections headed `Obsada`, `Cast`, `Uwagi`, `Notatki` or `Production notes` are excluded from speech. Unassigned text and verses report their source line for manual mapping.

Use `--start-line` and `--end-line` to select an excerpt and `--scene-id` and `--environment` to name its scene. The importer creates one scene and assigns event IDs on the first import. Review the reading copy against the approved Markdown, then edit `production.yaml` for further revisions and review any changes to speech.

## Render an offline preview

```bash
./audiobook --project docs/examples render DEMO
open docs/examples/output/preview.wav
```

The demo runs for 6.5 seconds. Its four test tones stand in for the intro, Funia, footsteps and Leon. After installing the locked Python dependencies, rendering works offline with no API key or external media tool.

For your own episode, put each dialogue take at `overrides/<event-id>.wav` in the episode directory and register effects under `assets` in the project manifest. The renderer accepts mono and stereo audio and writes a dry, stereo 48 kHz, 24-bit PCM preview to `output/preview.wav`. If a cue declares `duration_ms`, its resampled frame count must match exactly. The renderer reports missing or invalid media by cue and preserves the previous preview on input errors.

`output/timeline.json` lists the start frame, exclusive end frame and cursor position after each event. It also records the total frame count and the WAV's SHA-256 hash. An overlay starts at the current cursor plus its delay, and any tail extending beyond the final event is included in the WAV.

## Build a listening copy

```bash
./audiobook --project /path/to/workspace build TRAILER
```

`build` validates the script and checks all local cues before invoking FFmpeg. It uses only local media. A missing or invalid cue stops the build and identifies the event and source line. A failed build preserves the previous listening copy.

Successful builds write four files under the episode's `output/build/` directory.

- `master.wav` is a stereo 48 kHz, 24-bit WAV. The build applies a single gain adjustment to approach −16 LUFS integrated while reserving headroom for MP3 encoding.
- `preview.mp3` is a 192 kb/s stereo listening copy.
- `timeline.json` gives the frame positions of the cues and identifies the master WAV by its SHA-256 hash.
- `qc-report.json` records runtime, dialogue cues by speaker, loudness and true peak for each output, and any warnings. The build rejects format errors, duration mismatches between the mix and exports, and true peaks at or above 0 dBTP. It reports deviations from the −16 LUFS and −1 dBTP listening targets for review.

Set an optional script-level `duration_target` with `min_ms` and `max_ms` to flag runtime deviations in the report. The trailer uses 35–45 seconds. The [trailer checklist](TASKS.md#04-trailer) lists the expected asset paths and the listening checks. Copy the [trailer project](fixtures/Funiu_TRAILER_AudiobookEngine_v1) to your production workspace before adding recordings.

## Run tests

After installation, run the tests from the engine directory with `uv run --locked --no-sync pytest`. Pytest disables Python network sockets by default. Tests use temporary workspaces and synthetic audio. Set up FFmpeg on `PATH` to include the WAV and MP3 build integration test.
