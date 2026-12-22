# AudiobookEngine task tracker

The [demo](docs/examples/production.yaml) renders a 6.5-second mix offline. The trailer build is ready for local recordings.

Use this checklist for progress and the [implementation plan](IMPLEMENTATION_PLAN.md) for design details. Mark a task `[x]` once verified. For work in progress, add **Active** or **Blocked** beside its ID and note the next action. A step is complete when all its tasks are checked. Record listening decisions in the [pilot log](#pilot-log).

## Work order

| Step | Depends on | Days | Result |
| --- | --- | ---: | --- |
| [01 Bootstrap](#01-bootstrap) | — | 0.5 | Working CLI and environment checks |
| [02 Script compiler](#02-script-compiler) | 01 | 1–2 | Validated script and production plan |
| [03 Offline preview](#03-offline-preview) | 02 | 1–2 | Reproducible demo WAV |
| [04 Trailer](#04-trailer) | 03 | 1–2 | First listening copy |
| [05 Take management](#05-take-management) | 03 | 1–2 | Reusable, approved performances |
| [06 Optional synthesis](#06-optional-synthesis) | 05 | 1–2 | Budgeted ElevenLabs generation |
| [07 Prologue](#07-prologue) | 04, 05 | 1–2 | Multitrack mix with aligned stems |
| [08 Episode acoustics](#08-episode-acoustics) | 07 | 2–3 | S01E01 listening copy |
| [09 Release](#09-release) | 06, 08 | 1–2 | Verified local release package |
| [10 Web studio](#10-web-studio) | 09 | 6–10 | Complete browser workflow without ChatGPT |

Estimated effort is **16–28 engineering days**, excluding recording, approvals and artistic revisions. After 03, work on 05 can proceed while trailer recordings are pending. Steps 07–08 can use local voices while provider access is pending.

## 01 Bootstrap

- [x] **01.1** Create the Python package, `pyproject.toml`, `uv.lock` and `./audiobook` launcher. Verify a clean install and `--help`.
- [x] **01.2** Connect Typer to reusable engine functions. Resolve `--project`, `AUDIOBOOK_PROJECT` and project-relative media paths from another working directory.
- [x] **01.3** Add `doctor` checks for the workspace, FFmpeg, ffprobe and codecs. Test missing dependencies without an API key.
- [x] **01.4** Set up pytest with temporary projects and external networking disabled. Document the install and test commands.

## 02 Script compiler

- [x] **02.1** Define strict versioned YAML models for scenes, dialogue, effects and pauses. Keep event IDs stable across edits.
- [x] **02.2** Map approved Markdown to events. Test Polish punctuation, decimal commas, stage directions and multiline songs. Exclude production notes from speech.
- [x] **02.3** Resolve cast, emotions and assets. Report duplicate IDs, invalid timing, missing references and unassigned verses at their source locations.
- [x] **02.4** Run `validate` on the demo. Check the versioned `plan.json`, input hashes and reading copy against the original speaker order and text.

## 03 Offline preview

- [x] **03.1** Generate four distinct test WAVs and encode the [expected frame positions](IMPLEMENTATION_PLAN.md#3-script-and-timing-contracts) in a test before writing the scheduler.
- [x] **03.2** Load local takes and effects, convert to 48 kHz PCM and report missing files or duration mismatches without silently trimming audio.
- [x] **03.3** Schedule clips, pauses, delays and overlays in integer frames. Test an overlay that ends after the final pause.
- [x] **03.4** Render WAV and timeline JSON. Verify 312,000 frames, footsteps under Leon, two seconds of final silence and identical PCM on rerender.

## 04 Trailer

- [x] **04.1** Inventory the script, four voices, Biuro signature, two knock recordings and paper rustle. See the cue inventory below.
- [x] **04.2** Add local `build`, basic mastering, MP3 preview and a quality report. Verified that a missing cue stops export before launching any external process and preserves the previous build.
- [ ] **04.3 Blocked** The 40-second test build verified the 96,000-frame opening, 96,000 frames of thinking silence and all four speaker IDs. Repeat the checks with the production recordings, listen for matching knock spacing and a longer decay on `FX002` than `FX003`, and log the listening decision.
- [ ] **04.4 Active** Implementation and synthetic verification took less than one working day against the 1–2 day estimate for the step. Keep the remaining estimates until the first trailer build with production recordings has been reviewed.

### Trailer cue inventory

The [working script](fixtures/Funiu_TRAILER_AudiobookEngine_v1/episodes/TRAILER/source.md) and [production YAML](fixtures/Funiu_TRAILER_AudiobookEngine_v1/episodes/TRAILER/production.yaml) compile successfully. Script approval status is unverified. The paper rustle path is a proposed name. The opening signature must be exactly two seconds after conversion to 48 kHz.

| Cue | Required recording | Path from project root | Status |
| --- | --- | --- | --- |
| `FX001` | Biuro signature | `assets/sfx/01_Biuro.wav` | Missing |
| `FX002` | Three knocks with a long decay | `assets/sfx/S01E01_Stolek_B_dlugi.wav` | Missing |
| `F001` | Funia, bathroom question | `episodes/TRAILER/overrides/F001.wav` | Missing |
| `FX003` | The same three knocks with a short decay | `assets/sfx/S01E01_Stolek_A_krotki.wav` | Missing |
| `J001` | Julka, bathroom reaction | `episodes/TRAILER/overrides/J001.wav` | Missing |
| `L001` | Leon, measurement | `episodes/TRAILER/overrides/L001.wav` | Missing |
| `F002` | Funia, bridge for the strawberry | `episodes/TRAILER/overrides/F002.wav` | Missing |
| `FX004` | Paper rustle | `assets/sfx/TRAILER_Papier_truskawka.wav` | Missing |
| `FI001` | Fioletka, hammock | `episodes/TRAILER/overrides/FI001.wav` | Missing |
| `F003` | Funia, closing invitation | `episodes/TRAILER/overrides/F003.wav` | Missing |

`P001` is the scripted two-second thinking pause and needs no recording.

## 05 Take management

- [x] **05.1** Store immutable audio takes, checksums, selections and approvals in a local take library indexed by SQLite.
- [x] **05.2** Implement manual, hybrid and automatic resolution using the [take priority rules](IMPLEMENTATION_PLAN.md#4-voice-generation-and-cost-controls). Detect changed overrides and corrupt cache entries.
- [x] **05.3** Fingerprint the effective synthesis request. With a fake provider, verify that mix edits cause zero new requests and one independent line edit causes exactly one.
- [x] **05.4** Implement take selection, approval and explicit unlocking. Verify a new candidate preserves the selected take and changed text flags stale approval.

## 06 Optional synthesis

- [x] **06.1** Implement `estimate` with cache hits, characters, variants, missing recordings, dated rates and expected credits. Separate estimates from reported usage.
- [x] **06.2** Enforce run, episode and variant limits. Test that missing rates, missing caps and excessive estimates prevent paid calls.
- [x] **06.3** Connect ElevenLabs to `generate` and `retake`. Test character filtering, three variants, required recordings and credential redaction with a fake service.
- [x] **06.4** Reserve credits transactionally and save validated audio atomically. Simulate a crash after submission and verify recovery makes no duplicate request.
- [x] **06.5** Document the [optional live test](README.md#optional-one-line-polish-smoke-test) for one Polish line, covering account terms, model, voice, rates and explicit spending approval. Keep routine tests offline.
- [x] **06.6** Add [ElevenLabs sound effects](README.md#generate-and-reuse-sound-effects) with offline lookup, immutable WAVs and the shared speech budget. Verified generation against a simulated HTTP service, reuse across episodes and restores, recovery, corruption detection and release provenance. Live account verification remains optional.

## 07 Prologue

- [x] **07.1** Add named tracks, anchored effects, overlapping dialogue, ambience loops, fades and music ducking.
- [x] **07.2** Export aligned pre-master stems. The offline test and FFmpeg build test match their sum to the floating-point mix within `1e-12`.
- [ ] **07.3 Blocked** The synthetic test verifies three dialogue tracks, both chair source hash pairs and Julka’s final line. Obtain the approved *Zdjęcie dla babci* script and production recordings to repeat these checks on the pilot.
- [ ] **07.4 Blocked** The short automated fixture verifies a silent interval before the third chair and exercises the runtime warning. Build the production recordings, review the pause by ear, and log the runtime against the 2–3 minute target.

The [runnable synthetic prologue](README.md#try-the-synthetic-prologue) also passed the full build at **2:28.065**. Its 18 lines match the synthetic source, both chair replay hashes match, and Julka speaks last. The pre-master is silent for **1.4 seconds** before the third chair, and its seven stems sum to the same samples. The measurements apply to the synthetic build.

## 08 Episode acoustics

- [x] **08.1** Add room changes and convolution with preserved tails. Verified that both artificial bathroom profiles use the same dry knock hash, onset spacing and gain.
- [x] **08.2** Support recorded cues with transcripts. Verified that both synthetic verses use Tata’s single approved test take and that room edits preserve the dry WAV and approval.
- [x] **08.3** Add stereo movement. Verified that the artificial screw starts on the left and rolls toward the sofa on the right.
- [ ] **08.4 Blocked** The [synthetic S01E01](README.md#try-the-synthetic-s01e01) exercises the four voices, opening pair, short–long–short experiment and prediction pause. Repeat the [pilot review](IMPLEMENTATION_PLAN.md#6-production-acceptance-tests) with the approved script and production recordings.

## 09 Release

- [x] **09.1** Verified two-pass mastering and independent WAV and decoded MP3 measurements against the [release profile](IMPLEMENTATION_PLAN.md#7-release-and-verification).
- [x] **09.2** Verified that a mix edit invalidates listening approval and preserves approved individual takes.
- [ ] **09.3 Blocked** The release checks verify media provenance and exclude marked test fixtures and fake-provider takes. Production listening review on headphones and a small speaker requires the approved scripts and recordings.
- [x] **09.4** Verified the [local release package](README.md#prepare-and-export-a-release) and preservation of the previous release after technical QC and integrity failures.
- [x] **09.5** Restored a test episode and its take state into a clean workspace. The offline rebuild reproduced the build ID, timeline, transcript, and every decoded master sample with the same tool versions.
- [ ] **09.6** Detect suspected trailing breaths in individual dialogue takes before mixing. Flag each candidate in the build QC report with its cue ID and time range for listening review. Preserve natural breaths within sentences and keep the audio and cue timing intact. Verify that trailing breaths are flagged and that within-sentence breaths and final consonants are left alone.

## 10 Web studio

See the [backend review](docs/backend-review.md) for the engine entry points, verified behavior and open integration risks.

### 10a Project library · 1–2 days

- [x] **10a.1** Serve the bundled React and TypeScript project library through FastAPI. Verified the [offline browser workflow](docs/studio-api.md#build-and-verify-the-frontend) through `./audiobook studio` and `Audiobook Studio.command`.
- [x] **10a.2** Restrict the backend to the configured workspace, validate WAV uploads, reject untrusted origins and keep credentials on the server.
- [x] **10a.3** Create and reopen projects, manage titles and cast, and add, rename or reorder episodes through the Studio API. Default to manual recordings.

### 10b Script editor · 2–3 days

- [x] **10b.1** Support blank scenes, pasted text, Markdown and YAML imports. Edit speakers, dialogue, emotions, pauses, rooms and cue order without editing YAML.
- [x] **10b.2** Show errors beside affected lines. Save atomically and preserve IDs after reopening. Test conflicts with external edits.
- [x] **10b.3** Verified the offline browser editing workflow and compiled the saved script with the CLI. Keep the remaining estimate at **3–5 engineering days** for audio and takes, then build and release. Their main integration work is waveform navigation, background jobs and release approval.

### 10c Audio and takes · 2–3 days

- [x] **10c.1** Import voices, music and effects. Compare performances alone and in context, select a take and lock it.
- [x] **10c.2** Link waveform seeking to script lines in both directions. Adjust gain, delays, overlays and fades.
- [x] **10c.3** Show estimated cost and remaining budget before explicit Generate or Retake actions. Test rejected overspend and duplicate clicks with a fake provider.

### 10d Build and release · 1–2 days

- [x] **10d.1** Preview a scene or render the full production. Persist job progress, reconnect after refresh and cancel pending work without losing completed takes.
- [x] **10d.2** Link missing media to cues, flag outdated previews, block stale approvals and support QC review, approval and downloads.
- [x] **10d.3** Passed all four [Playwright scenarios](IMPLEMENTATION_PLAN.md#8-web-studio), including CLI audio parity, offline export, conflict handling and spending safeguards without ChatGPT or an OpenAI account.

## 11 Video

- [x] **11C.1** Render [local landscape and portrait previews](README.md#render-a-local-video-preview) from an archived master, with sample-based cuts, draft captions and protected pauses. On a working copy of S01E02, checked the 57.72 s landscape excerpt, the 25.05 s portrait clip and 90 held frames during the prediction pause.
- [x] **11C.2** Rendered the illustrated S01E02 pilot with 12 images, including dedicated portrait compositions for the flat bridge, bend, landing and feather. Verified the three excerpts with FFmpeg and ffprobe. The fruit stays on the bridge until the fall, and P002 holds one image without captions for 90 frames. Keep the two landscape detail cuts and the dedicated portrait compositions. The episode's preview package records render times, artwork revisions and the visual review. Producer review on a phone remains open before the full episode.
- [x] **11D.1** Build [local video candidates](README.md#build-local-video-candidates) for full-length YouTube, Spotify Clips and Shorts. Support clip selection, a named thumbnail shot and one encode for a shared vertical clip. Verified the Spotify and Shorts profiles with the S01E02 pilot assets on a working copy.
- [x] **11D.2** Complete the 30-shot S01E02 storyboard with the V3 landscape revisions and the dedicated portrait compositions for the selected clip.
- [ ] **11D.3** Add dissolves with reveal protection, manual caption timing and text edits, and a reusable render cache.
- [x] **11E.1** Verify candidate media, record stable build IDs and rights, and [approve and export a local package](README.md#approve-and-export-video). Tested with synthetic audio and artwork, including interrupted staging, stale candidates, checksum mismatches and separate projects with the same episode ID.
- [ ] **11E.2** Record release rights for the S01E02 V3 artwork, review the candidate and export the first approved production package.
- [x] **11G.1** Verified draft video from the registered v4 audio releases on an isolated project copy. `TRAILER` (`ea59bee1e429`, 39.061 s) preserves the two-second pause. `PROLOG` (`824b0f00d153`, 123.603 s) holds the shot through the pause before the third chair, cuts on that effect, and has a 28.134 s portrait excerpt ending before the first reveal. Studio API preview reports match the CLI reports. Added the [Studio review workflow and release checklist](docs/studio-api.md#review-a-trailer-or-prologue).
- [x] **11G.2** The producer accepted the illustrated trailer (`0c2b61a421e2`) and prologue (`f6e60b03e0006`) for local review. Verified both video orientations against the approved audio and checked the decoded cut at 1:57.100 for the third chair.
- [ ] **11G.3** Verify a second story world. Confirm artwork release rights before approving a package for export.

## Pilot log

Record the build ID and listening outcome when each pilot is reviewed. Add a row for each subsequent review so earlier decisions remain visible.

| Pilot | Build ID | Duration | Decision | Issues or follow-up task |
| --- | --- | --- | --- | --- |
| Trailer | — | — | Listening decision pending | Awaiting the recordings in the [trailer cue inventory](#trailer-cue-inventory). |
| Prologue | — | — | Listening decision pending | Awaiting the approved script and production recordings. |
| S01E01 synthetic | `f623cb9e3ee5` (master SHA-256 prefix) | 8:26.829 | Passed technical checks | Four speakers, a silent 3-second prediction pause, and matching opening and experiment renders for both room profiles. The empty room had 26.3 dB more energy after the dry knocks ended. The screw moved left to right, and the five stems summed exactly to the pre-master. |
| S01E01 production | — | — | Listening decision pending | Awaiting the approved script and production recordings. |
