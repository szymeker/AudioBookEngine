# Audiobook Studio project library and API v1

Start the local server with `./audiobook studio --workspace /path/to/library`. The launcher prints its loopback URL and opens the default browser. Use `--port 8765 --no-browser` for a fixed URL, or double-click `Audiobook Studio.command` on macOS. Workspace selection uses `--workspace`, `AUDIOBOOK_WORKSPACE`, the directory of a `project.yaml` selected via `--project` or `AUDIOBOOK_PROJECT`, then `~/Documents/Audiobook Studio`, in that order. The launcher creates the selected workspace directory when needed.

The bundled project library opens at the printed loopback URL. Create a project or select an existing one from the workspace list. Use Project settings for the title and production mode, Cast for speaking roles, and the episode arrows to change the running order. If a save detects an external edit, Studio shows the changed library fields and keeps your draft visible until you choose to load the disk version.

Open `/api/v1/openapi.json` on the printed loopback address for the OpenAPI contract. To serve an alternate build, pass `--ui-dir /path/to/dist`. The build must include `index.html`, reference local assets and live in a directory separate from the workspace.

## Build and verify the frontend

The React and TypeScript source is in `web/`. Node.js and pnpm are only needed for frontend development. The build writes the offline assets to `src/audiobook_engine/studio/web/`, where the Python package can serve them directly. Commit regenerated assets with frontend changes.

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
pnpm --dir web exec playwright install chromium
pnpm --dir web test
```

The smoke test launches `./audiobook studio` and `Audiobook Studio.command` against a temporary workspace. It exercises the bundled UI in Chromium and fails if a page requests anything outside the launcher's loopback origin. Set `STUDIO_BROWSER` to use an installed Chromium or Chrome executable. Installing the Playwright browser is only needed when using the Playwright-managed Chromium.

## Workspace and revisions

The library discovers `project.yaml` at the workspace root and in visible immediate child directories. New projects get their own child directory and default to `manual` mode. Project IDs stay stable when a project or episode title changes. Moving a project directory changes its ID. Project paths, provider settings, budget records and credentials stay on the server.

Studio and the CLI share the same manifest. A Studio save checks the SHA-256 revision of the manifest and atomically replaces the file. On `409 revision_conflict`, fetch the latest project before resubmitting an edit. Studio preserves settings outside the edited fields, including cast voice settings. Saves regenerate YAML formatting and comments are dropped. Project metadata and episode order live in `project.yaml`. Episode renames set an `episode_titles` override used by both Studio and the compiler. Existing scripts use their `production.yaml` title when the override is absent. New episodes start with a directory and an ID. The script editor will author `production.yaml` in Step 10b.

Requests use the printed `127.0.0.1` origin. Writes require `X-Audiobook-Studio: 1`. An untrusted `Host` or `Origin` is rejected. JSON requests use `Content-Type: application/json`. Errors follow this shape, with `fields` present even when empty.

```json
{
  "error": {
    "code": "invalid_episode_order",
    "message": "Include every episode ID exactly once.",
    "fields": [{"path": ["body", "episode_ids"], "code": "invalid_episode_order", "message": "Include every episode ID exactly once."}]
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
| `POST /projects/{project_id}/media` | Raw `audio/wav` body | `201` with media ID, size, frames, channels, sample rate and `Location` |
| `GET /projects/{project_id}/media/{media_id}` | Optional `Range` header | Staged WAV bytes |

Uploads accept mono or stereo RIFF/WAVE PCM recordings (integer or floating point) up to 64 MiB. The server validates the data before storing it under the project and assigns its own filename. Uploading stages audio for the browser. Attaching it to a cue or registering it as an asset belongs to the audio and takes workflow.
