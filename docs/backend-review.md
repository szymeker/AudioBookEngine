# Backend review before the web studio

The Python engine is ready for work on the studio. Start with the workspace and API boundary in 10a. The CLI currently trusts the person choosing local files. The browser needs a narrower interface.

## Coverage against the plan

| Steps | Verified behavior | Remaining acceptance work |
| --- | --- | --- |
| 01–03 | Strict YAML, Markdown import, stable cue IDs, local overrides and offline rendering. The demo has 312,000 frames at 48 kHz, including the overlay and final silence. | Confirm both FFmpeg and ffprobe are on the studio launcher's PATH. |
| 04, 07, 08 | Synthetic trailer, prologue and episode tests cover timing, aligned stems, ambience, convolution tails, recorded lyrics and stereo movement. | Approved pilot scripts, production recordings and listening decisions remain open in the [pilot log](../TASKS.md#pilot-log). |
| 05–06 | Take selection and approval, stale take detection, paid reservations, shared speech and effect budgets, recovery and offline reuse. The engine now checks the compiled input hashes before each paid submission. | Provider tests use a simulated HTTP service. Real usage headers, rates, formats, voice permissions and listening quality depend on the account and material. |
| 09 | FFmpeg integration tests cover mastering, decoded audio checks, provenance, listening approval invalidation, package integrity and restoring a project. Generated effects pass through the same provenance checks. | Production review on headphones and a small speaker is pending. |
| 10 | Engine functions are callable directly from Python. | FastAPI, the browser, workspace editing, background jobs and browser acceptance tests remain open. |

## Integration priorities

1. **Constrain file access before exposing routes.** [Project.resolve_media_path](../src/audiobook_engine/project.py) deliberately accepts external paths for CLI projects. Episode paths, assets, covers, overrides, state and outputs can also involve symlinks. Resolve opaque project and media IDs on the server. Check canonical paths against the configured workspace, validate uploads and reject untrusted origins. Test traversal, external absolute paths and symlink escapes before serving files.
2. **Make edits revision-aware.** [compile_script](../src/audiobook_engine/compiler.py) records input hashes and validates the whole script. The Markdown importer only creates a new script. Add conflict-checked atomic saves for the manifest and production YAML. Preserve event IDs, return structured field errors and associate previews with the input revision and media hashes. A speech or effect estimate displayed in the browser must be bound to the revision authorized by the user.
3. **Deduplicate long jobs across retries.** The [paid operation lock](../src/audiobook_engine/paid_synthesis.py) prevents simultaneous submissions. A second retake arriving after completion intentionally creates another paid candidate. Persist an action ID and its result before enabling browser retries. Return the existing job for duplicate IDs. Test refresh, cancellation between requests, crash recovery and a repeated retake after completion.
4. **Keep the provider boundary on the server.** Use [sound_effects.py](../src/audiobook_engine/sound_effects.py) and [paid_synthesis.py](../src/audiobook_engine/paid_synthesis.py) for explicit estimates and generation. Return only the fields needed by the browser. Serve verified audio by ID. Keep paths, raw ledger records and credentials private.
5. **Use the engine for parity tests.** Compare browser previews to [render_episode](../src/audiobook_engine/preview.py) and builds to [build_episode](../src/audiobook_engine/build.py). Keep [candidate preparation, approval and export](../src/audiobook_engine/release.py) separate. Run the four [browser scenarios](../IMPLEMENTATION_PLAN.md#8-web-studio) before declaring the studio ready.

## Reproducing the review

Run `./audiobook --project docs/examples doctor` and `.venv/bin/python -m pytest -q -rs` from the engine directory. The test configuration disables Python network sockets. FFmpeg integration cases skip if the executable is missing. This review ran the full suite with FFmpeg 7.1 temporarily on PATH. The default shell lacked both media tools and the temporary FFmpeg directory did not include ffprobe.
