# Audiobook Studio and API v1

Start the local server with `./audiobook studio --workspace /path/to/library`. The launcher prints its loopback URL and opens the default browser. Use `--port 8765 --no-browser` for a fixed URL, or double-click `Audiobook Studio.command` on macOS. Workspace selection uses `--workspace`, `AUDIOBOOK_WORKSPACE`, the directory of a `project.yaml` selected via `--project` or `AUDIOBOOK_PROJECT`, then `~/Documents/Audiobook Studio`, in that order. The launcher creates the selected workspace directory when needed.

The bundled project library opens at the printed loopback URL. Create a project or select an existing one from the workspace list. Use Project settings for the title and production mode, Cast for speaking roles, and the episode arrows to change the running order. If a save detects an external edit, Studio shows the changed library fields and keeps your draft visible until you choose to load the disk version.

## Edit an episode

Open **Script** beside an episode. Add a scene and choose its room, then add dialogue, recordings, pauses, room changes or media cues. **Paste text** adds one dialogue cue per nonblank line. Assign speakers and emotions using the project's cast and presets. Use the arrows to reorder scenes or cues.

**Import Markdown** accepts a file or pasted Markdown. Use a bold speaker label such as `**Narrator:**` at the start of a dialogue paragraph. Put timed directions such as `[Pauza 0,5 s]` and `[SFX: footsteps overlay]` on their own lines. **Import YAML** accepts a production file and uses the selected episode ID while retaining scene and cue IDs. Supply the companion Markdown when the YAML's source lines refer to a file outside the selected episode. Both imports replace the browser draft. Select **Save script** to publish it. Studio places validation errors beside the affected scene or cue.

Open `/api/v1/openapi.json` on the printed loopback address for the OpenAPI contract. To serve an alternate build, pass `--ui-dir /path/to/dist`. The build must include `index.html`, reference local assets and live in a directory separate from the workspace.

## Build and verify the frontend

The React and TypeScript source is in `web/`. Node.js and pnpm are only needed for frontend development. The build writes the offline assets to `src/audiobook_engine/studio/web/`, where the Python package can serve them directly. Commit regenerated assets with frontend changes.

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
pnpm --dir web exec playwright install chromium
pnpm --dir web test
```

The smoke test launches `./audiobook studio` and `Audiobook Studio.command` against a temporary workspace. It covers scene and cue editing, validation, both import formats, ID persistence, CLI compilation and conflicts with external edits. It exercises the bundled UI in Chromium and fails if a page requests anything outside the launcher's loopback origin. Set `STUDIO_BROWSER` to use an installed Chromium or Chrome executable. Installing the Playwright browser is only needed when using the Playwright-managed Chromium.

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
| `PATCH /projects/{project_id}` | `revision` and any of `title`, `mode`, `cast` | Updated project details. `cast`, when supplied, is the full map from character ID to `name` and optional `voice`. Characters referenced by production scripts must stay in the cast. |
| `POST /projects/{project_id}/episodes` | `revision`, `id`, `title` | `201` with updated project details |
| `PATCH /projects/{project_id}/episodes/{episode_id}` | `revision`, `title` | Updated project details |
| `PUT /projects/{project_id}/episodes/order` | `revision`, `episode_ids` | Updated details with the new order. Supply every current episode ID exactly once. |
| `GET /projects/{project_id}/episodes/{episode_id}/script` | | Script revision, editable production, saved YAML, editor choices and any validation issues |
| `POST /projects/{project_id}/episodes/{episode_id}/script/import` | `format` (`markdown` or `yaml`), `text`, optional companion `markdown` with YAML | Draft production and issues. Import prepares a draft in memory. |
| `PUT /projects/{project_id}/episodes/{episode_id}/script` | `revision`, edited `production`, imported `markdown` if it accompanies the draft | Saved script and new revision |
| `POST /projects/{project_id}/media` | Raw `audio/wav` body | `201` with media ID, size, frames, channels, sample rate and `Location` |
| `GET /projects/{project_id}/media/{media_id}` | Optional `Range` header | Staged WAV bytes |

Uploads accept mono or stereo RIFF/WAVE PCM recordings (integer or floating point) up to 64 MiB. The server validates the data before storing it under the project and assigns its own filename. Uploading stages audio for the browser. Attaching it to a cue or registering it as an asset belongs to the audio and takes workflow.
