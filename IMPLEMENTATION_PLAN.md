# AudiobookEngine implementation plan

**First delivery** — Turn a five-event [demo script](docs/examples/production.yaml) and local WAVs into a precisely timed preview on a Mac. Then produce the trailer, the prologue and S01E01 in that order. Each production adds a capability the next one needs.

**Release goal** — Create, edit, preview and export an audiobook in a local browser studio without ChatGPT, an OpenAI account or hand-editing YAML. The producer can replace a single line, audition it in context and rebuild without paying to synthesize unchanged speech. The CLI supports the same builds for automation. Publishing stays manual.

This is a proposed design. Both local directories were empty at planning time. The pilot briefs inform the acceptance tests below. Their source files, recordings, voices, usage terms and final mix settings still need verification during implementation.

## 1. Workspace and design

| Root | What goes there |
| --- | --- |
| `~/Development/AudiobookEngine` | Python package, `uv` lockfile, CLI launcher, schemas, tests, synthetic fixtures and documentation. No series-specific logic. |
| `~/Documents/ChatGPT/Audiobooki` | Proposed first series workspace. A project file maps episode IDs to directories, including `TRAILER`, `PROLOGUE` and `S01E01`. Select it via `--project` or `AUDIOBOOK_PROJECT`. |

Expose the same Python application functions through Typer and a local FastAPI server. Keep validation, rendering, take selection, approvals and budget checks in the engine. Serve the bundled React and TypeScript studio from FastAPI. The CLI works independently of the server.

Validate YAML with a safe loader and strict Pydantic models. Use SoundFile and NumPy for PCM, SciPy for convolution, FFmpeg and ffprobe for mastering, encoding and measurement. Track takes and spend in SQLite. Use pytest with external network access disabled by default. Local recordings support fully offline production. Only explicitly requested ElevenLabs synthesis needs an external service. Exclude ChatGPT and OpenAI integrations from both interfaces.

```text
AudiobookEngine/                     Audiobooki/                    # proposed
  pyproject.toml, uv.lock              project.yaml
  audiobook                            config/                      # cast, emotions, rooms, mix, budget
  src/audiobook_engine/                audio-library/               # asset registry and media
    cli.py, project.py, api/           episodes/S01/E01/
    script/, planning/                   source.md, production.yaml
    providers/, takes/                   overrides/, assets/, cover.png
    timeline/, mixer/                    output/
    mastering/, reports/               .audiobook/
  web/                                   state.sqlite3, takes/, cache/, runs/
  tests/
```

Resolve media paths relative to the project, even when running from the engine directory. Version scripts, configuration and asset metadata. Keep credentials in the environment. Back up original media, immutable takes, approvals and the spend ledger together. Only decoded intermediates and reproducible renders are disposable.

## 2. Implementation order

Track progress in the [task checklist](TASKS.md). Each step below has a completion test. Estimates are engineering days for one developer, including automated tests. They exclude obtaining recordings, waiting for approvals and artistic revisions. Re-estimate after the first real trailer.

| Step | Depends on | Estimate | Completion test |
| --- | --- | ---: | --- |
| 01 · Bootstrap | — | 0.5 | Create package, launcher, lockfile, test runner and `doctor`. A clean checkout reports missing tools, codecs and workspace settings without requesting an API key. |
| 02 · Script compiler | 01 | 1–2 | Load the demo and a temporary project. Emit a versioned plan and readable script. Reject duplicate IDs, unknown references and an unassigned song line with source locations. |
| 03 · Offline preview | 02 | 1–2 | Resolve local takes and assets, normalize their format, schedule sequential and overlaid clips, and write WAV plus timeline. Pass the exact frame test in §3. |
| 04 · Trailer delivery | 03 | 1–2 | Add basic mastering, MP3 preview and QC report. Complete the manual trailer test in §6 with local WAVs. A missing cue fails before export. |
| 05 · Take management | 03 | 1–2 | Add the SQLite ledger, immutable take store, fake provider, manual overrides, selection, approval and invalidation. Pass the rerun tests in §4. |
| 06 · Optional synthesis | 05 | 1–2 | Implement shared estimator, budget reservations, ElevenLabs adapter and retakes. Simulate a crash after submission. Resume without resending the uncertain request. |
| 07 · Prologue mix | 04, 05 | 1–2 | Add named tracks, anchored overlays, dialogue overlap, background loops, fades, music ducking and aligned stems. Pass the chair replay test. |
| 08 · Episode acoustics | 07 | 2–3 | Add room changes, convolution tails, stereo movement and recorded song cues. Pass the towel comparison and final screw movement tests. |
| 09 · Release | 06, 08 | 1–2 | Package validated outputs, transcript, subtitles and provenance. Rebuild a full episode from backed-up inputs with the network blocked. |
| 10 · [Web studio](#8-web-studio) | 09 | 6–10 | Create a project, edit scenes, audition takes, render, approve and export entirely in the browser. Pass the offline workflow and CLI parity tests in §8. |

**Milestones** — Offline demo after 01–03. Manual trailer after 04. Hybrid production after 05–06. Prologue and acoustic tests can proceed with recorded voices while provider access is pending. Budget roughly **10–18 engineering days** for the engine through 09 and **6–10 days** for the web studio, or **16–28 engineering days total**. Revisit the UI estimate after testing the first browser editing workflow.

## 3. Script and timing contracts

**Authoring.** Preserve approved Markdown as the comparison source. For each pilot, map the relevant script section into `production.yaml` once. Handle bold speaker labels, escaped Markdown, Polish punctuation, decimal commas in cues and bracketed directions. Map each source passage to an event or reviewed direction. Flag ambiguous prose for manual mapping. Exclude headings, cast lists and production notes from speech. Compare ordered speakers and spoken text against the approved source, preserving every verse. Once reviewed, edit YAML and generate the reading copy from it. Require review of spoken-text changes.

**Compilation.** Each scene has an ID, environment and ordered events. Give every event a stable episode-unique ID independent of its position. Start with `dialogue`, `sfx` and `pause`. Extend with `recording` (audio plus transcript), `ambience`, `music` and `environment`. Resolve cast, emotion presets and asset IDs into `plan.json` with source references and input hashes. Reject unknown keys, missing required effects, invalid timing and unsupported settings. Report missing generated voices as work to do during planning and as errors during rendering.

**Scheduling.** Convert sources once to 48 kHz PCM. Work in integer frames with exclusive end positions. A sequential clip begins at the cursor plus its delay and advances the cursor by delay, measured clip length and trailing pause. A pause advances only the cursor. An overlay starts relative to the cursor or a named earlier event and leaves the cursor unchanged. Keep late tails through the maximum of the cursor and all clip ends. Treat an explicit cue duration as a validation target. Require explicit trim, pad or loop instructions for a mismatch.

**First test to write.** Generate four distinguishable synthetic WAVs for the [demo](docs/examples/production.yaml). Use a dry studio profile and no automatic silence trimming. Assert these values against the pre-master mix and timeline.

| Event | Fixture length | Start frame | End frame | Cursor after event |
| --- | ---: | ---: | ---: | ---: |
| SIG01 · intro | 2.0 s | 0 | 96,000 | 96,000 |
| F001 · Funia | 1.0 s | 96,000 | 144,000 | 158,400 |
| FX01 · footsteps | 1.2 s | 158,400 | 216,000 | 158,400 |
| L001 · Leon | 0.8 s | 177,600 | 216,000 | 216,000 |
| P01 · response pause | 2.0 s | 216,000 | 312,000 | 312,000 |

Expect exactly **6.5 seconds**. Check both channels for the footsteps under Leon, silence during P01 and identical PCM on rerender. Lengthen the overlay past the final pause in a second test and ensure the tail survives.

## 4. Voice generation and cost controls

Use the same take resolver in estimation, generation and rendering. Choose a production mode per project or episode.

| Mode | Missing speech |
| --- | --- |
| `manual` | List required local WAVs by line ID. Never contact a provider. |
| `hybrid` | Prefer reviewed local overrides. Offer synthesis for the remaining misses. |
| `automatic` | Reuse valid selections and cached speech, then offer synthesis. Flag unexpected override files to avoid silently ignoring them. |

1. **Resolve a line.** Protect an approved take first. Require an explicit unlock to replace it. Otherwise prefer an applicable `overrides/<line-id>.wav`, then the selected compatible take, then a matching default cached take. Snapshot overrides by checksum. Flag changed text, changed overrides and stale approvals for review. Never synthesize a cue marked as a required recording.
2. **Key by sound.** SHA-256 hash canonical JSON of provider, model, voice, language, exact submitted text, effective emotion and voice settings, explicit context and request format. Exclude gain, timing, room, music and encoding. Store several immutable take IDs per key. A retake creates a new candidate and leaves the selected take intact. Keep a hash of the source file and the exact request fingerprint with each take.
3. **Estimate before spending.** Show characters, unique request count, cache hits, manual lines, missing recordings, variants, estimated credits and optional currency using a dated, configurable rate table. Separate estimates from provider-reported usage. Verify model, output format, available voices, billing basis and usage permissions for the actual account before the first live run. Do not hard-code plan prices. Block paid execution when rates or limits are missing.
4. **Reserve before sending.** Enforce the lower of the per-run cap and remaining episode budget, including earlier runs, outstanding reservations and retakes. Limit variants per line. Reject a batch exceeding the estimate cap before sending any request. Use a transaction to reserve credits and prevent duplicate work. These are local estimates, so reconcile actual usage and stop on discrepancies.
5. **Recover safely.** Persist request status before sending. Validate returned audio, write to a temporary file, atomically rename and commit the take and spend. On uncertain timeout or crash, retain the reservation and reconcile before retrying. Redact keys from logs. Test the adapter against a fake service before an explicitly authorized one-line Polish smoke test.

**Regression checks** — With a fake provider, generate two different lines, rerun unchanged, change a pause, swap an effect, change gain and export again. Expect two total requests. Edit one unapproved line without shared context and expect one additional request. Request three variants and expect three new takes within budget. Selection and rendering add zero requests. Repeat with a corrupt cache entry, a stale approval and an insufficient budget. Each must surface a diagnostic without silently spending.

## 5. Operator workflow

Proposed commands, shown from the engine directory. Only `generate`, `retake` and `sfx generate` with an explicit spending limit can make paid requests. Without the flag they show an estimate. `build` combines validation, local rendering and preview checks. If takes are missing, it prints the missing IDs and estimate and stops.

```bash
export AUDIOBOOK_PROJECT="$HOME/Documents/ChatGPT/Audiobooki/project.yaml"
./audiobook doctor
./audiobook validate TRAILER
./audiobook build TRAILER
./audiobook estimate S01E01
./audiobook generate S01E01 --character julka --max-credits 500
./audiobook retake S01E01 J001 --variants 3 --max-credits 200
./audiobook select S01E01 J001 --take 2
./audiobook render S01E01
./audiobook approve S01E01 --take-set
./audiobook build S01E01 --release
./audiobook approve S01E01 --mix "$BUILD_ID" --reviewer "Producer name"
./audiobook release S01E01
```

The example caps illustrate CLI syntax. Choose real limits after estimation. Review the rendered take set before take approval. Listen to the release candidate on headphones and a small speaker and set `BUILD_ID` to the ID printed by `build --release` before approving the mix. Mix approval binds to the plan, selected media and mix settings. A mix-only edit requires a new listening review while preserving approved individual takes. Release writes a local package only.

## 6. Production acceptance tests

Use generated test audio in continuous integration. Run these listening checks separately with the approved Polish scripts and real assets. Keep a short record of the reviewed build ID, issues and decision for each pilot.

| Pilot | What the producer should hear | What to verify automatically |
| --- | --- | --- |
| **Trailer** · 35–45 s | The Biuro signature, two sets of matching knocks with different decays, the thinking pause and paper rustle. Funia, Julka, Leon and Fioletka remain distinct. | `01_Biuro.wav` occupies the first 96,000 frames. Preserve the two-second pause. Check duration and all four voices. Start with pre-rendered short and long knocks. |
| **Prologue** · *Zdjęcie dla babci* · 2–3 min | Three speakers only. Tata operates the recorder. Leon’s low chair scrape and Julka’s squeak replay in order, followed later by a short silence before the third chair. Julka speaks last. | Compare every spoken line with the approved source. Verify identical source hashes for both chair replays. Flag duration deviations without padding or rewriting. |
| **S01E01** · *Kto ukradł głos taty?* · 8–10 min | Four voices. Opening knocks decay slowly, then quickly. The later experiment goes short, long, short with a prediction pause. Tata sings both lines. The screw rolls toward the sofa. | Check the current script revision, both sung lines in one approved recording and transcript, the same dry source, onset spacing and dry gain across the experiment, distinct room tails, and the intended stereo pan. |

For the bathroom experiment, compare the pre-rendered pair with a single dry recording processed through `bathroom_empty` and `bathroom_towels`. Apply each room response once. Check that the long version has more late energy, then audition the contrast without narration. The prediction pause must remain clear. Preserve the dry take of Tata’s song so the room can change independently.

## 7. Release and verification

- **Mix** in floating point. Export full-length, time-aligned pre-master stems per character plus effects, ambience, signatures and music. Sum them in a test and compare with the pre-master mix within floating-point tolerance.
- **Master** with a two-pass loudness measurement. Proposed starting profile is stereo 48 kHz, 24-bit WAV, 192 kb/s stereo MP3, −16 LUFS integrated ±0.5 LU and true peak at or below −1 dBTP. Measure the WAV and decoded MP3 independently. Allow encoder padding in duration checks. Fail on clipping, invalid samples, missing cues or out-of-range loudness.
- **Review** dialogue clarity, Polish pronunciation, musical balance, room transitions and meaningful silences on headphones and a small speaker. Flag unexplained gaps separately from scripted pauses. Keep approval and media provenance records for voices, effects, music and artwork.
- **Package** into `output/<build-id>/` only after checks pass. Include master WAV, distribution MP3, preview MP3, transcript TXT, line-timed SRT, timeline JSON, HTML report, stems and supplied cover. Keep the report and diagnostics for failed builds without replacing the last successful release.
- **Reproduce** using a manifest with engine version, dependency and FFmpeg versions, config hashes, source hashes, selected take IDs, QC measurements and estimated versus recorded usage. Restore into a temporary workspace. Compare timeline, transcript and decoded master PCM under pinned tools. Confirm zero network requests.

## 8. Web studio

**Step 10** delivers a single-user web app on the Mac. A local launcher starts the server on the loopback interface and opens the studio in the default browser. Offer a double-click launcher and `./audiobook studio`. Once installed, the browser workflow requires no terminal commands. Bundle all scripts, fonts and audio player assets locally.

| Work item | Estimate | Browser workflow |
| --- | ---: | --- |
| 10a · Project library | 1–2 days | Create or reopen a project in the configured workspace. Add, rename and order chapters or episodes. Set the title, cast and production mode. Default to manual recordings. |
| 10b · Script editor | 2–3 days | Start with a blank scene, paste text or import Markdown or production YAML. Assign speakers, edit lines and emotions, reorder scenes and cues, insert pauses and set room profiles. Show validation errors beside the affected line. Save and reopen without losing event IDs. |
| 10c · Audio and takes | 2–3 days | Import local voices, effects and music. Compare takes alone or with adjacent lines. Adjust gain, delays, overlays and fades. Seek from a waveform to the matching script line and back. Select and lock a performance. |
| 10d · Build and release | 1–2 days | Preview a scene or render the full production. Show progress, failures and missing media. Review the mix and QC report, approve the current revision, then export the §7 package and download individual files. |

**Shared state.** Save edits through the engine to the same project files and SQLite store as the CLI. Use revision checks and atomic writes. If the file changed on disk, offer a comparison before saving. Keep each render tied to an input snapshot. Mark earlier previews as outdated after edits and prevent approval of a stale build.

**Long jobs.** Run synthesis and rendering in a background worker. Return a job ID and persist progress and diagnostics so refreshing the browser reconnects to the job. Prevent duplicate submissions. Cancellation stops pending work and preserves completed takes and any unresolved spend reservations.

**Privacy and spending.** Restrict file access to the configured project workspace, validate uploads and reject requests from untrusted origins. Keep API keys on the server. In hybrid or automatic mode, show the selected lines, estimated credits and remaining budget before a separate Generate or Retake action. Require an explicit cap and apply §4 on the server. Saving, previewing, building and exporting never trigger synthesis.

**Acceptance tests** — Automate the following in a browser with Playwright.

1. Block all non-loopback traffic and remove provider credentials. Create a blank project, enter the five demo events through the editor, attach the four WAVs and save. Reopen, render and verify the 6.5-second timeline from §3. Compare it and the decoded pre-master audio with a CLI build of the saved project.
2. With release-eligible local recordings, preview a scene, switch one take, change a pause and rebuild. Refresh during rendering, reconnect to the same job, review QC, approve and download the release. Verify that only one build ran and no external requests occurred.
3. Remove a required asset and check that the UI links to the affected cue and blocks release. Restore it, then edit the project externally and verify that a stale browser tab cannot overwrite the change.
4. With a fake synthesis provider, verify that an over-budget retake makes zero requests and a double-click on an authorized single retake makes exactly one. Confirm that the browser never receives provider credentials.

## 9. Start here

Implement 01–03 as the first working slice. Create a temporary project and generate the four fixture WAVs in tests before implementing the scheduler. No pilot assets or credentials are needed. For 04, inventory the approved trailer script, signature, knock pair, rustle and four voices. Record missing items explicitly. Keep synthetic fixtures out of release packages.

Keep application functions independent of terminal prompts from step 01 so the web studio can reuse them. [Explicit effect generation](README.md#generate-and-reuse-sound-effects) is available before the studio. Defer speech-to-text comparison, automatic generation during production and publishing integrations until the pilot reviews show which manual tasks still take the most time.
