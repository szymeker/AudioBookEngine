# AudiobookEngine

AudiobookEngine is a local Python engine and CLI for compiling scripts, managing takes, mixing audio and exporting releases. The browser Studio supports project setup, script editing, take review, scene previews, rendering, QC approval and release downloads. See the [Studio guide](docs/studio-api.md) for launch instructions and API contracts.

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

## Open Audiobook Studio

```bash
./audiobook studio --workspace "$HOME/Documents/ChatGPT/Audiobooki"
```

The launcher binds to `127.0.0.1` and opens the default browser with the bundled project library. Double-click `Audiobook Studio.command` on macOS to launch with the default workspace. Once the Python dependencies are installed, Studio runs offline without Node.js or provider credentials. See the [Studio guide](docs/studio-api.md) for workspace selection and frontend development.

## Compile a script

```bash
./audiobook --project docs/examples validate DEMO
```

The command reads [the project manifest](docs/examples/project.yaml) and [the production script](docs/examples/production.yaml), then writes `output/plan.json` and `output/reading-copy.txt` under the episode directory. The plan includes the ordered events, resolved references, source locations, SHA-256 hashes of the authoring inputs, and the resolved take or a diagnostic for each dialogue cue. Validation checks effect IDs against the asset registry. Rendering also verifies effect WAVs and blocks on unusable takes.

Use the demo manifest as a template. Each `episodes` entry maps an episode ID to a directory with `production.yaml` and, when available, the approved `source.md`. Declare cast members with a display `name` and optional `voice`, and emotion presets with an optional `instruction`. Register scene environments in the optional `environments` list, which defaults to `[studio]`.

Declare shared assets under `assets` and episode-specific assets under `episode_assets.<episode-id>`. All local asset paths are relative to the project. A cue uses the same `asset` ID in either case. When both namespaces contain that ID, the episode entry takes precedence. Project-wide room impulse responses use the shared namespace.

```yaml
assets:
  theme: {path: assets/theme.wav}
episode_assets:
  DEMO:
    footsteps: {path: media/footsteps.wav}
```

In Studio, the project’s **Assets** view groups entries under **General** and each episode. Choose a namespace when adding audio there. Audio added from a cue goes into that episode’s namespace.

In version 1, every scene has an `id`, `environment` and ordered `events`. Each event has an explicit ID unique within the episode. Keep it when editing or moving the event. Dialogue requires `character`, `emotion` and `text`. An effect requires `asset` and `mode` (`sequential` or `overlay`). Pauses require a positive `duration_ms`. YAML timing fields use integer milliseconds. See [Multitrack mixing](#multitrack-mixing) for clip timings and routing.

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

For your own episode, put each dialogue take at `overrides/<event-id>.wav` in the episode directory and register effects in the project manifest. The renderer accepts mono and stereo audio and writes an unmastered stereo 48 kHz, 24-bit PCM preview to `output/preview.wav`. The renderer reports missing or invalid media by cue and preserves the previous preview on input errors.

`output/timeline.json` lists the start frame, exclusive end frame and cursor position after each event. Audio entries include the track and source file's SHA-256 hash, so you can verify that repeated cues use the same recording. The timeline also records the total frame count and the preview WAV's SHA-256 hash.

## Multitrack mixing

- Dialogue goes to `dialogue-<character-id>`. Available media tracks are `effects`, `signatures`, `ambience` and `music`. Use `track: signatures` for an opening signature. Declare additional track IDs under the episode's `tracks`, with one of those four roles as the value. Effects default to `effects`. Cues of type `ambience` or `music` require an `asset` and use the matching track role.
- Dialogue defaults to `sequential`. Ambience and music default to `overlay`. Sequential clips advance the cursor through the audio and any `pause_after_ms`. An overlay leaves the cursor in place and may extend the overall mix. Add `delay_ms` to any clip to delay its start.
- An overlay can use `anchor: {event: T001, point: end, offset_ms: -150}` to start 150 ms before the end of an earlier event. `point` defaults to `start`, `offset_ms` defaults to zero, and `delay_ms` is added to the anchor time. Anchors can cross scenes and must resolve at or after frame zero. To overlap dialogue, set its `mode` to `overlay` and anchor it to the earlier line.
- A media cue plays the entire recording by default. Set `duration_ms` to a shorter value to trim playback from the end. Use `loop: true` to extend playback beyond the recording length. The renderer repeats the source from the beginning and cuts the last iteration at the target. For a seamless loop, use a recording with matching endpoints. `fade_in_ms` and `fade_out_ms` are linear and apply to the ends of the resulting clip. Their combined length must fit within that clip.
- Set `music_ducking: {attenuation_db: 8, attack_ms: 100, release_ms: 250}` on the episode to lower music during scheduled dialogue. Attack leads into the start of the line and release starts at its end. Overlapping lines apply the strongest attenuation at each frame. Ambience and effects keep their authored gain.
- A `pause` advances the cursor. To create audible silence, keep overlapping media clear of the pause interval.

## Episode acoustics

Register an impulse-response WAV as an asset and reference its asset ID from a room profile in `project.yaml`.

```yaml
assets:
  towels_ir: {path: assets/rooms/towels.wav}
rooms:
  bathroom_towels: {impulse_response: towels_ir, wet_gain_db: -6}
```

Set `environment: bathroom_towels` on a scene or insert an event such as `{id: TOWELS-ON, type: environment, environment: bathroom_towels}` to switch rooms at the cursor. The setting applies to subsequent cues in script order, including anchored overlays. Each scene establishes its own environment. The built-in `studio` and names listed only under `environments` are dry.

Use an impulse response containing reflections, with the direct impulse removed. The renderer sums the original clip and the convolved reflections once. `wet_gain_db` adjusts the reflections independently of the cue gain. Set `reverb: false` for pre-rendered effects or any cue that should bypass the room. A room change preserves earlier tails. The timeline logs the room and impulse-response hash per processed cue and gives the exclusive `tail_end_frame` separately from the dry `end_frame` used for timing and anchors. Allow the tail to decay before a pause that needs to be silent.

Use `pan: -0.5` for a fixed position or `pan: {start: -0.9, end: 0.9}` for linear movement across the clip. Values run from −1 at hard left through 0 at center to +1 at hard right. Stereo sources are balanced by attenuating the opposite channel. The cue's gain, fades and pan feed both the direct sound and the room response.

Create a `recording` event for sung or otherwise prerecorded words. Give it a `character` and a multiline `transcript` for the whole performance. Supply one dry `overrides/<event-id>.wav` and approve it with the existing `approve` command. The reading copy and timeline include the transcript, and the original WAV is snapshotted in the take library. Room and pan changes preserve the take approval.

## Manage dialogue takes

Put WAVs at `overrides/<line-id>.wav` under the episode directory. The first time the engine resolves one, it snapshots the WAV under `.audiobook/takes/` and records its SHA-256, dialogue revision and take ID in `.audiobook/state.sqlite3`. Back up the entire `.audiobook/` directory alongside the scripts and original media. Use `takes` to find the stored WAVs for auditioning.

```bash
./audiobook --project docs/examples takes DEMO F001
./audiobook --project docs/examples select DEMO F001 --take 1
./audiobook --project docs/examples approve DEMO F001
./audiobook --project docs/examples unlock DEMO F001
```

Use the ID shown by `takes` when selecting a performance. `approve` locks the take used for that line, and `approve DEMO --take-set` locks all resolved lines together. Rendering includes the take IDs, provenance and checksums in the timeline. Mix edits retain line approvals. If an approved cue's text changes or its override is replaced, unlock the line, review the new take and approve it again. An approved snapshot remains available if you archive its original override WAV. If an unlocked override still contains the bytes first recorded against older dialogue, supply an updated WAV. Restore missing or corrupt snapshots from backup to preserve their take IDs and approvals.

Set `mode` in `project.yaml` or override it in the episode's `production.yaml`.

| Mode | Take resolution |
| --- | --- |
| `manual` (default) | Use approved takes, local overrides and compatible library takes. List any remaining WAVs needed by cue ID. |
| `hybrid` | Use the same priority and allow explicit generation for dialogue still missing a take. |
| `automatic` | Use approved takes, compatible selections and cached speech. Report unexpected override files. |

Set `required_recording: true` on a dialogue event to require a local recording in every mode. An applicable override takes priority over an unlocked selection. Move that override out of the episode's `overrides/` directory to use the selection.

For offline synthesis testing, set the project to `hybrid` or `automatic`, assign each test character a `voice`, and add this to `project.yaml`.

```yaml
synthesis:
  provider: fake
  model: tone-v1
  request_format: wav
```

Run `generate DEMO --fake` to fill missing test takes or `retake DEMO F001 --fake --variants 3` to add candidates. The fake provider produces short test tones. The request fingerprint covers the exact text, voice, language, effective emotion and voice settings, explicit `context`, provider, model and request format. `voice_settings` can be set on the synthesis configuration, character, emotion and line, in that order of precedence. Gain, timing and scene changes reuse the same take. Rendering and building use the local library and recordings offline.

## Optional ElevenLabs synthesis

Set `mode: hybrid` or `mode: automatic` and give each character that can be synthesized a `voice` set to its ElevenLabs voice ID. Add the synthesis and budget settings to `project.yaml`. With `provider: elevenlabs`, omitting `model` selects Eleven v4 (`eleven_v4`). Replace the placeholders with the verified rate, its date and the approved episode cap.

```yaml
synthesis:
  provider: elevenlabs
  request_format: wav_24000
  rates:
    eleven_v4:
      as_of: "YYYY-MM-DD"
      credits_per_character: "ACCOUNT_RATE"
budget:
  episode_max_credits:
    S01E01: APPROVED_EPISODE_CREDITS
  max_variants_per_line: 3
```

The adapter accepts ElevenLabs WAV and MP3 output formats and stores generated takes as WAV. Use `voice_settings` for delivery parameters and `context.previous_text` or `context.next_text` for continuity. Emotion instructions remain production notes. For a model that supports inline audio tags, put them in the submitted text and include them in the estimate. [ElevenLabs Create speech reference](https://elevenlabs.io/docs/api-reference/text-to-speech/convert/)

```bash
./audiobook estimate S01E01
./audiobook estimate S01E01 --character julka
./audiobook estimate S01E01 J001 --variants 3
./audiobook generate S01E01 --character julka --max-credits "${RUN_CREDITS:?set an approved run cap}"
./audiobook retake S01E01 J001 --variants 3 --max-credits "${RUN_CREDITS:?set an approved run cap}"
```

Without `--max-credits`, `generate` and `retake` print the same offline estimate. The estimate counts text characters including punctuation and whitespace, rounds predicted credits up per request and reuses compatible cached takes. When two missing lines have identical synthesis requests, generation submits one request. To display a currency estimate, add `price: {currency: PLN, per_credit: "YOUR_PRICE"}` to the model's rate. Provider-reported usage, settled credits and held reservations are shown separately. [ElevenLabs character counting](https://elevenlabs.io/docs/help-center/account/general/how-is-character-length-calculated)

Paid commands read `ELEVENLABS_API_KEY` from the process environment. The full estimate must fit both the run cap and the remaining episode budget before the first call. The variant limit applies per line per run. Retakes create candidates while preserving the line's selection and approval. Cues marked `required_recording` stay in the local recording workflow.

### Generate and reuse sound effects

Use a project asset with either a local `path` or a `sound_effect` request. Existing local files are never replaced. The example uses an existing `footsteps` asset ID. Merge these keys into `project.yaml`, keeping the rest of the cast, assets and budget. Replace the three placeholders with verified values for your account.

```yaml
mode: hybrid
assets:
  footsteps:
    sound_effect:
      text: "Three distinct footsteps on a wooden floor, dry, no voices."
      duration_ms: 1200
      model_id: eleven_text_to_sound_v2
      prompt_influence: 0.3
      loop: false
      output_format: mp3_44100_128
sound_effect_rates:
  eleven_text_to_sound_v2:
    as_of: "YYYY-MM-DD"
    credits_per_second: "ACCOUNT_RATE"
budget:
  episode_max_credits:
    DEMO: APPROVED_EPISODE_CREDITS
```

Reference the asset from an `sfx` or `ambience` cue in `production.yaml`. The engine requires an explicit request duration of 500–30,000 ms for cost estimation. The last four request fields above show their defaults. The adapter also supports `eleven_text_to_sound_v3` and `wav_24000`, `wav_44100` or `wav_48000` where available. Confirm the [ElevenLabs sound effects options](https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert) and [account rate](https://elevenlabs.io/pricing) before spending.

In Studio, use **Generate effect** on a sound effect or ambience cue to enter a prompt, review credits, and attach the generated audio. [Studio sound-effect workflow and API](docs/studio-api.md#import-and-audition-audio)

The asset's `loop` asks for a seamless source. The cue's `loop` and `duration_ms` control playback independently. Leave the cue duration unset to play the full returned audio, or set a shorter duration to trim it.

```bash
./audiobook sfx estimate DEMO footsteps
./audiobook sfx generate DEMO footsteps --max-credits "${RUN_CREDITS:?set an approved run cap}"
./audiobook sfx fetch DEMO footsteps
./audiobook sfx list
```

At the command line, pass a positive cap to `sfx generate` to authorize an effect. Omitting the cap prints the estimate. A cache miss requires hybrid or automatic mode, `ELEVENLABS_API_KEY`, a dated rate for the chosen effect model and an episode budget. Speech and effects share the lock, reservations and budget. Each estimate rounds up to whole credits. Actual charges can differ. The [recovery workflow](#recover-an-interrupted-request) applies to both.

`sfx fetch` verifies the checksum and prints the absolute WAV path. Missing or corrupt audio returns a nonzero exit code. `sfx list` shows the project inventory, including older versions. The request fingerprint covers the exact prompt, duration, model, loop, influence, format and provider. Reusing the request across cues or episodes costs zero credits. The original episode keeps the charge. The engine saves request metadata in SQLite and stores validated WAVs in `.audiobook/takes/`. Keep that directory with the database when backing up. Record rights for the stored WAV hash before release.

Python callers can pass an asset ID used by the episode or a `SoundEffect` value directly. The following example only reads the estimate and cache.

```python
from audiobook_engine.compiler import compile_script
from audiobook_engine.script import SoundEffect
from audiobook_engine.sound_effects import estimate_sound_effect, fetch_sound_effect, generate_sound_effect

episode = compile_script("DEMO")  # Uses AUDIOBOOK_PROJECT
effect = SoundEffect(text="Three distinct footsteps on a wooden floor, dry, no voices.", duration_ms=1200)
estimate = estimate_sound_effect(episode, effect)
print(estimate.credits, estimate.remaining)
take = fetch_sound_effect(episode, effect)
if take:
    print(episode.project_root / take.path)
```

After explicit approval, call `generate_sound_effect(episode, effect, max_credits=approved_cap)` for a verified `Take`. A programmatic request leaves YAML untouched. Give an asset the same settings to use it in a mix. Recompile for the latest cue resolutions before inspecting the plan. Render, build and release always compile afresh and never submit provider requests.

### Recover an interrupted request

Each request is recorded in `.audiobook/state.sqlite3` before submission. When usable audio is saved and the reported credits are at or below the estimate, the engine settles the request at the reported amount and continues the batch. A timeout, process crash, unusable response, missing usage or charge above the estimate stops the batch. Unresolved requests hold their estimated credits or the higher reported amount until reconciled, and further paid runs in the project are blocked. The next paid or reconciliation operation can release reservations that were never submitted.

In Studio, open **Review generation** and use **Reconcile outstanding synthesis** to compare the estimate with the reported credits, verify the amount in provider history, and confirm the actual credits. Studio preserves any saved take and updates the review for the remaining dialogue.

```bash
./audiobook reconcile S01E01
./audiobook reconcile S01E01 "$REQUEST_ID" --confirmed-credits "$VERIFIED_CREDITS"
./audiobook reconcile S01E01 "$REQUEST_ID" --confirmed-credits "$VERIFIED_CREDITS" --audio recovered.wav
```

Match the unresolved request against the account history using the provider request ID when available, or its submission time, model, voice and line. Record zero credits only after confirming that the request incurred no charge. If the provider produced usable audio, recover it as WAV with `--audio` so a resumed generation can reuse it. When a usable take was already saved, settle the credit amount without supplying another WAV. [ElevenLabs generation history](https://elevenlabs.io/docs/api-reference/history/list) · [ElevenLabs usage response headers](https://elevenlabs.io/docs/api-reference/introduction/)

### Optional one-line Polish smoke test

1. Use a disposable project with `language: pl`, a short dialogue line such as “Jak brzmią te kroki?” and an authorized voice. Confirm that your account permits the intended audiobook use, the voice and model support Polish, and the account enables the chosen output format. Review the applicable terms and confirm whether provider history is available for reconciliation. [ElevenLabs terms](https://elevenlabs.io/terms-of-use) · [ElevenLabs Create speech reference](https://elevenlabs.io/docs/api-reference/text-to-speech/convert/)
2. Verify the account's API credit rate and how its usage appears in the provider response and history. Enter the dated rate for the chosen model and the approved episode budget. Run `estimate DEMO F001` to inspect the charge for one request. [ElevenAPI pricing](https://elevenlabs.io/pricing/api) · [ElevenLabs usage response headers](https://elevenlabs.io/docs/api-reference/introduction/)
3. After the operator explicitly approves the spend, set `ELEVENLABS_API_KEY` through the shell or a secret manager and run `./audiobook retake DEMO F001 --variants 1 --max-credits "${RUN_CREDITS:?set an approved run cap}"` against the disposable project. Check the stored WAV for Polish pronunciation and compare the estimated and recorded credits with account history. Use `reconcile` for unresolved requests before another paid request.

Routine tests use a fake service with networking disabled.

## Build a listening copy

```bash
./audiobook --project /path/to/workspace build TRAILER
```

`build` validates the script and checks all local cues before invoking FFmpeg. It uses only local media. A missing or invalid cue stops the build and identifies the event and source line. Missing dialogue takes also trigger an offline estimate. A failed build preserves the previous listening copy.

Successful builds write these files under the episode's `output/build/` directory.

- `master.wav` is a stereo 48 kHz, 24-bit WAV. The build applies a single gain adjustment to approach −16 LUFS integrated while reserving headroom for MP3 encoding.
- `preview.mp3` is a 192 kb/s stereo listening copy.
- `timeline.json` gives the frame positions of the cues and identifies the master WAV by its SHA-256 hash.
- `pre-master.wav` and the `stem-*.wav` files are stereo 48 kHz, 64-bit floating-point RF64 WAVs from before mastering. Each active track gets a full-length stem with gain, fades and ducking applied. Import every stem at frame zero and sum them at unity gain to reconstruct the pre-master mix.
- `qc-report.json` records runtime, dialogue cues by speaker, the file for each stem, loudness and true peak for the listening copies, and any warnings. The build rejects format errors, duration mismatches between the mix and listening copies, and true peaks at or above 0 dBTP. It reports deviations from the −16 LUFS and −1 dBTP listening targets for review.

Set an optional script-level `duration_target` with `min_ms` and `max_ms` to flag runtime deviations in the report. The prologue target is `{min_ms: 120000, max_ms: 180000}`. The trailer uses 35–45 seconds. The [trailer checklist](TASKS.md#04-trailer) lists the expected asset paths and the listening checks. Copy the [trailer project](fixtures/Funiu_TRAILER_AudiobookEngine_v1) to your production workspace before adding recordings.

### Try the synthetic prologue

The [synthetic prologue script](fixtures/prologue_synthetic/source.md) exercises the recorder, both chair replays, the pause before the third chair, dialogue overlap, music ducking and aligned stems. It uses original placeholder dialogue and generated effects. On macOS with the Polish Zosia system voice installed and FFmpeg on `PATH`, run these commands from the engine directory.

```bash
uv run --locked --no-sync python fixtures/prologue_synthetic/generate_audio.py
./audiobook --project fixtures/prologue_synthetic build PROLOGUE
open fixtures/prologue_synthetic/output/build/preview.mp3
```

The generator uses the local speech service and gives Tata, Leon and Julka different rates and pitches. Generated media and build outputs are local and ignored by Git. Keep this fixture in the test workflow.

### Try the synthetic S01E01

The [synthetic episode](fixtures/s01e01_synthetic/source.md) includes pre-rendered opening knocks, a short–long–short room comparison with a prediction pause, a two-line synthetic song and a screw that rolls toward the sofa on the right. Run the fixture on macOS with the Polish Zosia system voice installed and FFmpeg on `PATH`.

```bash
uv run --locked --no-sync python fixtures/s01e01_synthetic/generate_audio.py
./audiobook --project fixtures/s01e01_synthetic approve S01E01 T-SONG
./audiobook --project fixtures/s01e01_synthetic build S01E01
open fixtures/s01e01_synthetic/output/build/preview.mp3
```

The script, voices, impulse responses and effects are artificial test material. Generated WAVs, take approvals and listening copies stay local.

## Prepare and export a release

Record the source and usage rights for each selected recording, effect, music cue, ambience loop, impulse response, and any cover you supply. Add one entry under `release.media` in `project.yaml` for each distinct SHA-256 digest. Use `shasum -a 256 path/to/media` to obtain the digest. The release check reports missing digests alongside their cue IDs and paths. A selected take uses the checksum of its immutable WAV in `.audiobook/takes/`.

```yaml
release:
  cover: artwork/cover.png  # Optional. Give the cover its own entry in media.
  media:
    "<64 lowercase hex characters>":
      source: Recording session or licensed library reference
      rights: Release permission or license reference
```

Set `release.synthetic: true` for a test-only project or `synthetic: true` on an individual test media entry. The release workflow rejects both and also rejects takes generated by the fake provider.

```bash
./audiobook build S01E01 --release
./audiobook approve S01E01 --mix "$BUILD_ID" --reviewer "Producer name" --notes "Listening notes"
./audiobook release S01E01
```

`build --release` writes the candidate to `output/review/<build-id>/` and prints its ID. It uses two-pass mastering and measures the 48 kHz stereo 24-bit WAV and both decoded 192 kb/s stereo MP3s against −16 LUFS integrated ±0.5 LU and a maximum true peak of −1 dBTP.

Before approving, open `qc-report.html` in the candidate directory and listen to `preview.mp3` on headphones and a small speaker. Check dialogue clarity, Polish pronunciation, musical balance, room transitions, and silences. The report lists scripted pauses and delays separately from unexplained quiet intervals. Set `BUILD_ID` to the ID you reviewed. The approval records your name, review time, playback devices, and any notes. Changes to the plan, selected media, or mix require a new release build and listening approval. Individual take approvals persist across mix edits.

`release` writes the approved package to `output/<build-id>/`. It includes the master WAV, distribution and preview MP3s, transcript, line-timed SRT, timeline, HTML and JSON QC reports, pre-master mix, aligned stems, supplied cover, and a manifest with artifact hashes, provenance, tool versions, approval, and estimated and recorded synthesis credits. Earlier release directories remain available after a failed attempt. See `output/release-failures/` for the failed attempt’s diagnostics.

### Restore and verify a release

Back up the authoring files, original media, and entire `.audiobook/` directory, including immutable takes, approvals, and the SQLite spend ledger. Capture the backup while project operations are idle. Keep a copy of the release manifest, engine revision and `uv.lock`, and the matching FFmpeg binary. Keep any media stored outside the project with the backup and restore its configured paths.

Restore the project to a clean directory, use the Python and FFmpeg versions in the manifest, and install the locked dependencies before going offline. Run `build S01E01 --release` against the restored project. Compare the transcript and timeline SHA-256 values under `files`, and the decoded master hash under `qc.audio["master.wav"].decoded_pcm_sha256`. That hash covers interleaved little-endian 32-bit samples from the decoded 24-bit WAV. If the restored build ID matches the approval, run `release S01E01` to reproduce the package offline.

## Check audio sources for video

Use the optional video extra to check FFmpeg and ffprobe, H.264 and AAC encoding, the filters used by the video workflow, PNG and JPEG support, the bundled subtitle font, and available project disk space.

```bash
uv sync --locked --extra video
./audiobook --project /path/to/project video doctor
```

Video diagnostics report FFmpeg text filters as optional. Pillow provides image support and access to the bundled Lato Regular font. [Lato source and license](https://github.com/google/fonts/tree/main/ofl/lato)

List the exported audio releases for an episode. Each verified release shows its archived title, duration, and full build ID. Supply an MP3 to identify all releases whose `distribution.mp3` is byte-identical.

```bash
./audiobook --project /path/to/project video sources EPISODE
./audiobook --project /path/to/project video sources EPISODE --match-mp3 /path/to/episode.mp3
```

The source check uses the episode directory mapped in `project.yaml`. It reads the approval from each archived export, recomputes the original manifest ID, verifies the source file checksums and compares the master's frame count and sample rate with the timeline. It reports rejected exports separately. Builds under `output/review` are listening candidates. Listing sources works with the standard audio installation.

## Plan video and import artwork

```bash
./audiobook --project /path/to/project video brief EPISODE --audio-build FULL_BUILD_ID
./audiobook --project /path/to/project video validate EPISODE --draft
./audiobook --project /path/to/project video import EPISODE --manifest /path/to/batch/images.yaml
./audiobook --project /path/to/project video status EPISODE --json
./audiobook --project /path/to/project video select EPISODE IMAGE_ID FULL_SHA256
```

The brief command prints the path to a revision under the episode's `output/video/brief` directory. It contains archived speech paired with event IDs and sample times, a storyboard template, a report of gaps for the selected range, and a catalog of visual references. Use `--from EVENT --until EVENT` to prepare an excerpt with an exclusive end. The brief includes `assets/visual/style.md` when available. To include a reference image, add `--reference ID` for each selected ID. Define references in `assets/visual/references.yaml` with `schema_version: 1` and a `references` mapping from IDs to entries with `description` and `path` fields. Reference paths are relative to `assets/visual`.

Copy the template into the mapped episode directory as `video.yaml` and fill in the shots. An `at` value can be an event ID, `0` for the beginning of the master, or an anchor such as `{event: D002, point: end, offset_ms: 100}`. The first shot starts at the beginning of the storyboard range. Each shot ends where the next begins, and the final shot ends with the range. Use `portrait_image` for a dedicated portrait ID or `portrait_crop: [left, top, width, height]` for a 9:16 crop in normalized image coordinates. Use `validate --draft` before generating illustrations, then `status` to find pending artwork and available versions. Both commands support `--json`.

Put each batch's `images.yaml` next to its artwork. The file paths are relative to that directory.

```yaml
schema_version: 1
episode: EPISODE
images:
  - id: bridge-bend
    file: bridge-bend.png
    orientation: landscape
    source: Generated from approved project references
    rights: Approved for this production
    rights_scope: release
    references: [bridge]
```

Import accepts fully decodable PNG or JPEG files up to 32 MiB and 40 million pixels. Orientations are `landscape` and `portrait`, with proportions within a factor of 1.25 of 16:9 or 9:16, respectively. Apply EXIF rotation before importing. The first version becomes selected, and subsequent versions are available through `video select`. Reimporting identical bytes and metadata preserves the index. To complete provenance or clear `review_required`, reimport the same bytes with the updated fields. Valid files in a mixed batch are imported, and the command exits with an error if any item was rejected.

## Render a local video preview

```bash
./audiobook --project /path/to/project video preview EPISODE --from D001 --until D008
./audiobook --project /path/to/project video preview EPISODE --clip CLIP_ID
./audiobook --project /path/to/project video preview EPISODE --from D010 --until D012 --orientation portrait
```

The range defaults to the storyboard range. `--from` and `--until` select event starts, with an exclusive end. `--clip` uses the range of a named storyboard clip and defaults to portrait. Each run prints the path to a new directory under `output/video/preview` with `preview.mp4` and `report.json`. The report records the source build, sample range, shot cuts, selected image versions, placeholders and render time.

Previews use 30 fps at 960 × 540 in landscape or 540 × 960 in portrait, with H.264 and stereo AAC. The audio is cut at the source sample boundaries. Cuts appear on the first video frame at or after their anchors. A missing image or missing portrait composition produces a labeled placeholder. For motion, `start_crop` and `end_crop` are normalized within the selected composition. A protected pause freezes motion and suppresses captions until the pause ends.

Landscape previews include `subtitles.srt`. Portrait previews burn in up to two lines at once with the bundled Lato font. Only dialogue and recordings fully inside the excerpt are captioned. Longer captions receive approximate timing based on text length. A clip with `captions: none` disables captions. The preview sizes are for local review.

## Build local video candidates

```bash
./audiobook --project /path/to/project video build EPISODE
./audiobook --project /path/to/project video build EPISODE --targets spotify,shorts --clip CLIP_ID
./audiobook --project /path/to/project video build EPISODE --targets youtube,spotify,shorts
```

`youtube` is the default profile and requires a storyboard spanning the entire audio release. Omit `range` and start the first shot at `at: 0` to include the opening and the full tail. The build produces a 1920 × 1080 MP4, `subtitles.srt`, and a 1280 × 720 `thumbnail.jpg`. Set `thumbnail_shot: SHOT_ID` in `video.yaml` to use that shot's starting composition. Otherwise the thumbnail uses the first shot.

`spotify` and `shorts` produce 1080 × 1920 MP4s using storyboard clips with the matching target. A profile selects its sole matching clip automatically. Use `--clip` when there are several matches. The selected ID must target each requested vertical profile. Spotify requires a clip of 15–90 seconds with burned-in captions and an MP4 up to 1 GB. When the same clip targets both profiles, the build encodes it once.

All three profiles use 30 fps H.264 and stereo AAC at 48 kHz. The renderer requires usable artwork for every shot in the requested outputs and keeps the selected source audio range. Use `video preview` to review plans with missing illustrations.

A completed build lives in `output/video/build/VIDEO_ID`. Its ID records the source audio release, resolved edit, selected artwork with its provenance, captions, font and renderer profile. Repeating the same build verifies and reuses the candidate. Unselected illustration variants and working notes leave that ID intact.

Open the MP4s and the shot grids before approving. The report records the measured stream formats, frame counts, sampled audio comparisons against the master and locations of decoded review frames. The manifest contains the input provenance, artwork rights to confirm and checksums for every deliverable. For episode-specific title, description and platform settings, add a `publishing` mapping to `video.yaml` with `title`, `clip_title`, `description` and optional `audience` and `ai_disclosure`. The build includes these suggestions in `publishing.md`.

## Approve and export video

```bash
./audiobook --project /path/to/project video status EPISODE --video VIDEO_ID --json
./audiobook --project /path/to/project video approve EPISODE --video VIDEO_ID --reviewer "Producer Name"
./audiobook --project /path/to/project video release EPISODE --video VIDEO_ID
```

Artwork defaults to `rights_scope: review` for local evaluation. After verifying release rights, record the source and terms in `source` and `rights`, set `rights_scope: release` and clear any `review_required` flag. Reimport the selected bytes with the updated metadata and build the candidate again. Changing the rights text without specifying a scope restores the review scope.

Approval records the reviewer, date and checksums of the candidate they watched. Approval and export both require current inputs, complete files and release rights for every used illustration. Export verifies the staged files again, then publishes the whole local package atomically under `output/video/release/VIDEO_ID`. Find upload assets in `media` and the manifest, approval, technical report, shot grids and publishing notes in `review`.

The episode's **Video** page in Audiobook Studio uses the same storyboard, artwork and renderer. See [Edit and release video](docs/studio-api.md#edit-and-release-video) for the browser workflow and API.

## Run tests

After installation, run the tests from the engine directory with `uv run --locked --no-sync pytest`. Pytest disables Python network sockets by default. Tests use temporary workspaces and synthetic audio. Set up FFmpeg on `PATH` to include the WAV and MP3 build integration test.
