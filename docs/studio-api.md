# Audiobook Studio and API v1

Start the local server with `./audiobook studio --workspace /path/to/library`. The launcher prints its loopback URL and opens the default browser. Use `--port 8765 --no-browser` for a fixed URL, or double-click `Audiobook Studio.command` on macOS. Workspace selection uses `--workspace`, `AUDIOBOOK_WORKSPACE`, the directory of a `project.yaml` selected via `--project` or `AUDIOBOOK_PROJECT`, then `~/Documents/Audiobook Studio`, in that order. The launcher creates the selected workspace directory when needed.

The bundled project library opens at the printed loopback URL. Create a project or select an existing one from the workspace list. Use Project settings for the title and production mode, Cast for speaking roles, and the episode arrows to change the running order. If a save detects an external edit, Studio shows the changed library fields and keeps your draft visible until you choose to load the disk version.

## Edit an episode

Open **Script** beside an episode. Add a scene and choose its room, then add dialogue, recordings, pauses, room changes or media cues. **Paste text** adds one dialogue cue per nonblank line. Assign speakers and emotions using the project's cast and presets. Use the arrows to reorder scenes or cues.

**Import Markdown** accepts a file or pasted Markdown. Use a bold speaker label such as `**Narrator:**` at the start of a dialogue paragraph. Put timed directions such as `[Pauza 0,5 s]` and `[SFX: footsteps overlay]` on their own lines. **Import YAML** accepts a production file and uses the selected episode ID while retaining scene and cue IDs. Supply the companion Markdown when the YAML's source lines refer to a file outside the selected episode. Both imports replace the browser draft. Select **Save script** to publish it. Studio places validation errors beside the affected scene or cue.

Open `/api/v1/openapi.json` on the printed loopback address for the OpenAPI contract. To serve an alternate build, pass `--ui-dir /path/to/dist`. The build must include `index.html`, reference local assets and live in a directory separate from the workspace.

## Import and audition audio

Save dialogue or recording cues, then open **Takes** on a cue to **Import voice WAV**. The first compatible recording fills an empty cue. Additional imports appear alongside earlier recordings and synthesized takes. **Play alone** plays the source WAV. **In context** substitutes that take in a scene audition, including the surrounding cues and current mix settings. Use **Select take** and **Lock current take** to publish your choice to the CLI's take library.

Choose a WAV or MP3 file from **Assets → Add asset** or from the audio picker on a sound effect, ambience or music cue. Studio converts MP3s to WAV on import. Importing from a cue also selects the asset in the draft. Save the script to attach the asset. Open **Mix settings** to adjust gain, delay and fades. Choose **Overlay** under **Playback** to layer a cue with another sound, then set the anchor cue, anchor point and offset if needed.

In a hybrid or automatic episode, select **Generate effect** on a sound effect or ambience cue. Enter a new asset ID, sound prompt and duration, or choose an existing generated effect. A cue's **Sound description** supplies the initial prompt. Select **Estimate effect** to see the cost and remaining episode budget, then authorize the credits to generate the audio. Studio selects the asset on the cue, fills its description from the prompt, and gives you a WAV preview. **Save script** writes the cue and its `description` to `production.yaml`. New effects appear in the episode's Assets group. Identical cached audio can be reused for zero credits. Paid generation uses the same server credential and episode budget as speech. [Sound-effect rate configuration](../README.md#generate-and-reuse-sound-effects)

The asset and effect selectors mark WAV availability next to each name. For generated assets, Studio checks the cached WAV matching the current prompt. The script response exposes WAV status in `options.asset_wavs` and recording lengths in `options.asset_durations_ms` where available.

Under **Mix settings**, **Duration (ms)** defaults to the recording length. Enter a smaller value to shorten playback from the end, or clear the field to restore the full recording. To extend playback beyond the recording length, enable **Loop audio**.

**Load scene waveform** plays the saved scene mix. Select a cue marker or seek on the waveform to find its script cue. Use **Seek waveform** on a script cue to move playback back to its start. The audition lists any unavailable cues it skipped. Keep the project's `.audiobook/` directory when moving or backing up the project. It contains the take database, take WAVs and imported assets referenced by the script.

In hybrid and automatic projects, use **Review generation** for missing dialogue or **Review retake** for alternatives to a line. Studio shows the planned lines, estimated credits, any configured monetary price and the remaining episode budget. Enter a run cap and use **Generate** or **Retake** to authorize that review. The server checks the current script, dated rate, episode budget and variant limit again before submitting. One review can start at most one run. Refreshing Studio during a run reconnects to its status. **Cancel synthesis** stops pending requests and preserves completed takes and any unresolved spend. Provider credentials stay in the local server's environment.

When usable audio is saved and the reported credits are at or below the estimate, Studio settles the request at the reported amount and continues generation. When synthesis stops with outstanding requests, **Reconcile outstanding synthesis** lists the project-wide requests with their estimated and reported credits, submission time, provider request ID when available, and any saved take. Check ElevenLabs history, enter the verified amount in **Actual credits**, and select **Confirm credits**. Studio keeps the saved audio and refreshes the open estimate after the final request is settled. Authorize the new estimate to generate the remaining dialogue.

## Build and release an episode

Save the script, then use **Preview scene** for a WAV and scene timeline or **Render episode** for a full listening mix, timeline and measurements. **Build release candidate** runs the CLI's release checks, including provenance and two-pass mastering. Release provenance comes from the `release.media` entries in `project.yaml`. See [Prepare and export a release](../README.md#prepare-and-export-a-release).

Studio persists render progress and cue diagnostics. Refreshing or reopening the script reconnects to the job. **Cancel render** stops pending stages, including publication. Use the cue links to find missing or invalid audio in the script. Edits to the saved inputs or a change to the selected media mark earlier renders as outdated.

Review the candidate's audio and QC results. Confirm the listening review, enter the reviewer and select **Approve mix**. **Export release** writes the verified package to the episode's `output/<build-id>/` directory. **Release downloads** links each packaged file, including the WAV, MP3s, transcript, subtitles, timeline, QC reports, manifest, stems and supplied cover. The approval binds to the current render inputs and the same build ID used by the CLI.

## Edit and release video

Open **Video** from an episode. Choose a verified audio export, then create a storyboard, import a YAML file or prepare a brief with selected visual references. The shot editor uses archived event IDs and dialogue. Set the anchor, illustration, motion and crops for each shot, then define vertical clips and their target profiles. The YAML editor exposes the full storyboard schema. Structured saves regenerate YAML formatting. If `video.yaml` changes on disk, Studio keeps your draft and shows both saved versions before you resolve the conflict.

Select multiple PNG or JPEG files and assign each one to an illustration ID. Studio reports the results per image and lets you compare and select imported versions. Choose the preview orientation and a clip, the storyboard range or a custom event range. The player supports shot seeking, landscape captions and a portrait caption guide. Render jobs persist by project and episode across page refreshes. An interrupted Studio process leaves a job available for inspection and retry.

**Build candidate** runs the same renderer, checks and output profiles as `audiobook video build`. Review the MP4s, report and shot grids. After confirming artwork release rights, record the reviewer and export the approved package. The package uses the same content ID and files as the CLI. See [Approve and export video](../README.md#approve-and-export-video).

### Review a trailer or prologue

1. Compare the full ID in **Audio source** with the project's release record. Studio and `video sources` read `<episode>/output/<build_id>`. If the approved package lives in a separate production copy, use an isolated copy of the project and place the exported package under that episode's `output/<build_id>`. Verify the ID and, when available, match the distribution MP3 before starting the storyboard.
2. Use **Prepare brief** to hand off the archived events and selected references. A square cover can serve as a reference for new landscape and portrait artwork. Check the storyboard with a landscape preview and a named portrait clip. Labeled placeholders let you review cuts, pauses and captions before artwork import.
3. Keep the trailer's inviting final line in the cut. For a prologue with a late reveal, place the reveal shot on the event that makes it audible and protect the preceding pause. For example, use `at: FX014` and `reveal_at: FX014` when that event starts the reveal in the selected export. End the promotional excerpt before the reveal and check that its boundaries preserve complete lines.

### Video release checklist

- Confirm the source build ID, the full-length mix and the clip boundaries. Watch the shots around the protected pauses and reveals.
- Watch the vertical MP4 on a phone. Check that the subjects stay in frame and the captions clear the player controls. Check the landscape SRT and thumbnail separately.
- Resolve missing artwork and review flags. Confirm provenance and release rights for the exact selected image versions, then build the final candidate.
- Check the report and play the final candidate before recording approval. Check the files under **Release downloads** after the local export. Use the trailer's promotional metadata and the prologue's episode metadata in their respective uploads.

### Video API

The paths below are relative to `/api/v1/projects/{project_id}/episodes/{episode_id}/video`. Writes use the Studio header. Storyboard and render requests use the storyboard `revision`.

| Method and path | Request or result |
| --- | --- |
| `GET /sources`, `GET /sources/{build_id}/events` | Verified audio releases, visual references and sample-accurate event times with dialogue |
| `GET /storyboard`, `PUT /storyboard` | Saved YAML, editable plan, validation and artwork status. Save with `revision` and either `yaml` or `plan`. |
| `POST /brief`, `GET /brief/{revision}/{name}` | Prepare with `revision`, `audio_build_id`, optional `span` and `references`. Download the resulting files. |
| `POST /uploads`, `POST /images` | Upload raw PNG/JPEG bytes, then import with `revision` and the manifest's image entries using upload IDs in `file`. |
| `GET /images/{image_id}/{digest}`, `PUT /images/{image_id}/selection` | View a stored version or select it with `revision` and `sha256`. |
| `GET /jobs`, `POST /jobs` | Recent jobs or start a `preview` with optional `orientation`, `clip` or `span`, or a `build` with `targets` and optional `clip`. |
| `GET /jobs/{job_id}`, `POST /jobs/{job_id}/cancel`, `GET /artifacts/{job_id}/{name}` | Job progress, cancellation and files. MP4s support HTTP Range. `captions.vtt` exposes the render's SRT in browser format when present. |
| `GET /approvals/{video_id}`, `POST /approvals/{video_id}` | Verify a candidate and its rights or approve with `revision` and `reviewer`. |
| `POST /releases/{video_id}`, `GET /releases/{video_id}/{folder}/{name}` | Export with `revision` and download files from `media` or `review`. |

## Build and verify the frontend

The React and TypeScript source is in `web/`. Node.js and pnpm are only needed for frontend development. The build writes the offline assets to `src/audiobook_engine/studio/web/`, where the Python package can serve them directly. Commit regenerated assets with frontend changes.

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
pnpm --dir web exec playwright install chromium
pnpm --dir web test
```

The smoke test launches `./audiobook studio` and `Audiobook Studio.command` against a temporary workspace. It checks the 6.5-second demo timeline and decoded pre-master audio against the CLI, reconnects to an in-progress release build, approves and downloads its package, and verifies missing-media links and external-edit conflicts. A fake provider checks overspending, duplicate retakes and credential privacy. The Studio processes and Chromium use loopback-only traffic. Put FFmpeg on `PATH` and set `STUDIO_BROWSER` to use an installed Chromium or Chrome executable. Installing the Playwright browser is only needed when using the Playwright-managed Chromium.

## Workspace and revisions

The library discovers `project.yaml` at the workspace root and in visible immediate child directories. New projects get their own child directory and default to `manual` mode. Project IDs stay stable when a project or episode title changes. Moving a project directory changes its ID. Project paths, provider settings, budget records and credentials stay on the server.

Studio and the CLI share `project.yaml` and each episode's `production.yaml`. Episode renames set an `episode_titles` override used by both Studio and the compiler. Saves regenerate YAML formatting and comments are dropped.

Project saves check the manifest's SHA-256 revision. Script saves check a revision that covers the production YAML, the project manifest and the current Markdown source. Studio validates the draft and publishes the YAML atomically. On `409 revision_conflict`, fetch the latest version. The browser shows the original and disk YAML and keeps the draft visible until you choose to load the disk version.

Studio keeps imported Markdown under the episode's `sources/` directory, using the content hash as the filename. The production YAML references it with `source_sha256`. Keep that directory with the episode when backing up or moving a script. Existing scripts with `source.md` continue to use it.

Requests use the printed `127.0.0.1` origin. Writes require `X-Audiobook-Studio: 1`. An untrusted `Host` or `Origin` is rejected. JSON requests use `Content-Type: application/json`. Errors follow this shape, with `fields` present even when empty.

```json
{
  "error": {
    "code": "invalid_episode_order",
    "message": "Include every episode ID exactly once.",
    "fields": [{"path": ["body", "episode_ids"], "code": "invalid_episode_order", "message": "Include every episode ID exactly once.", "line": null}]
  }
}
```

## Routes

All routes below are relative to `/api/v1`.

| Method and route | Request | Result |
| --- | --- | --- |
| `GET /health` | | Server status |
| `GET /projects` | | Project summaries and issues for unreadable workspace entries |
| `POST /projects` | `title`, optional `mode` | `201` with project details and `Location` |
| `GET /projects/{project_id}` | | Project details with `revision`, `cast` and ordered `episodes` |
| `GET /projects/{project_id}/assets` | | Registered audio assets, script uses and stored sound-effect versions |
| `POST /projects/{project_id}/assets` | Asset `name` and staged WAV `media_id` | `201` with the registered local asset. An existing asset with the same ID is preserved. |
| `GET /projects/{project_id}/assets/{asset_id}/audio` | Optional `Range` header for browser-supported files | Audio for a registered local asset |
| `GET /projects/{project_id}/cast` | | Characters, scripted lines and stored take variants across episodes |
| `PATCH /projects/{project_id}` | `revision` and any of `title`, `mode`, `cast` | Updated project details. `cast`, when supplied, is the full map from character ID to `name` and optional `voice`. Characters referenced by production scripts must stay in the cast. |
| `POST /projects/{project_id}/episodes` | `revision`, `id`, `title` | `201` with updated project details |
| `PATCH /projects/{project_id}/episodes/{episode_id}` | `revision`, `title` | Updated project details |
| `PUT /projects/{project_id}/episodes/order` | `revision`, `episode_ids` | Updated details with the new order. Supply every current episode ID exactly once. |
| `GET /projects/{project_id}/episodes/{episode_id}/script` | | Script revision, editable production, saved YAML, editor choices and any validation issues |
| `POST /projects/{project_id}/episodes/{episode_id}/script/import` | `format` (`markdown` or `yaml`), `text`, optional companion `markdown` with YAML | Draft production and issues. Import prepares a draft in memory. |
| `PUT /projects/{project_id}/episodes/{episode_id}/script` | `revision`, edited `production`, imported `markdown` if it accompanies the draft | Saved script and new revision |
| `POST /projects/{project_id}/media` | Raw `audio/wav` or `audio/mpeg` body | `201` with media ID, stored WAV size, frames, channels, sample rate and `Location` |
| `GET /projects/{project_id}/media/{media_id}` | Optional `Range` header | Staged WAV bytes |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/assets` | Script `revision`, uploaded `media_id` and asset `name` | Updated script revision and asset choices |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/effects/estimate` | Script `revision`, asset `name` and `sound_effect` for a new ID | Request settings, credit estimate, remaining episode budget, any cached `take_id` and any generation issue. Runs offline. |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/effects` | Same fields as the estimate and explicit `max_credits`. Use `0` for cache-only use. | WAV `take_id` and updated `script`. Registers a new asset in the episode namespace. |
| `GET /projects/{project_id}/episodes/{episode_id}/audio/cues/{cue_id}/takes` | Script `revision` query parameter | Candidate takes, active take and lock state |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/cues/{cue_id}/takes` | Script `revision` and `action`. For `import`, include `media_id` and `label`. For `select`, include `take_id`. | Updated takes and lock state |
| `GET /projects/{project_id}/takes/{take_id}` | Optional `Range` header | Take WAV |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/audition` | Script `revision`, `cue_id` and optional `take_id` | Multipart response with a JSON timeline and scene WAV |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/synthesis` | Script `revision`, optional retake `line_id` and `variants` | Single-use review ID, planned lines, estimated credits and remaining budget |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/synthesis/{review_id}` | Explicit `max_credits` | `202` with job status for this review |
| `GET /projects/{project_id}/episodes/{episode_id}/audio/synthesis/{review_id}` | | Current job status and outcome |
| `POST /projects/{project_id}/episodes/{episode_id}/audio/synthesis/{review_id}/cancel` | Empty JSON object | Cancels pending synthesis requests |
| `GET /projects/{project_id}/synthesis/requests` | None | Lists unresolved synthesis requests across the project |
| `POST /projects/{project_id}/synthesis/requests/{request_id}` | Episode ID and confirmed credits | Records verified credits and preserves any saved take |
| `GET /projects/{project_id}/episodes/{episode_id}/renders` | | Recent render jobs with progress, cue diagnostics and revision status |
| `POST /projects/{project_id}/episodes/{episode_id}/renders` | Script `revision`, `kind` and `scene_id` for `scene` jobs | `202` with a persisted scene, episode or release job |
| `POST /projects/{project_id}/episodes/{episode_id}/renders/{job_id}/cancel` | Empty JSON object | Stops pending work for the render |
| `POST /projects/{project_id}/episodes/{episode_id}/renders/{job_id}/approve` | `revision`, `reviewer`, `listened: true`, optional `notes` | Records listening approval for a current release candidate |
| `POST /projects/{project_id}/episodes/{episode_id}/renders/{job_id}/export` | Script `revision` | Packages the current approved release |
| `GET /projects/{project_id}/episodes/{episode_id}/renders/{job_id}/files/{name}` | Optional `Range` header | Render artifact for review |
| `GET /projects/{project_id}/episodes/{episode_id}/renders/{job_id}/downloads/{name}` | Optional `Range` header | Individual file from the exported release |

Uploads accept mono or stereo RIFF/WAVE PCM (integer or floating point) and MP3 files up to 64 MiB. Studio converts MP3s to 24-bit PCM WAV at the original sample rate and channel count, with a 512 MiB limit on decoded samples. The server validates uploads and assigns its own filename. Use the takes or asset route to attach a staged upload.

For new sound effects, send `sound_effect` with `text` and `duration_ms` (500–30,000). The API also accepts `model_id`, `prompt_influence`, `loop` and `output_format`. Omit `sound_effect` to use the registered settings for an existing generated asset. Fetch the resulting WAV from the project takes route. Update the cue with the returned script revision to use the asset in a mix.
