"""Review and authorize speech synthesis from the local Studio."""

import fcntl
import logging
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from fastapi import BackgroundTasks

from audiobook_engine.paid_synthesis import (
    Estimate, estimate_synthesis, pending_synthesis, reconcile_synthesis, run_paid_synthesis, validate_synthesis,
)
from audiobook_engine.studio.audio import EpisodeAudio
from audiobook_engine.studio.contracts import (
    CreditConfirmation, ReviewLine, StudioError, SynthesisQuote, SynthesisRequest, SynthesisReview,
    SynthesisSettlement, SynthesisStatus,
)
from audiobook_engine.studio.job_store import SynthesisJob
from audiobook_engine.studio.media import check_state, state_path
from audiobook_engine.synthesis import canonical_json, fingerprint
from audiobook_engine.take_library import TakeError, TakeLibrary

logger = logging.getLogger(__name__)


def _signature(estimate: Estimate) -> str:
    return fingerprint(canonical_json({
        "jobs": [
            (job.line.id, job.line.request.fingerprint, job.variants, job.credits_per_variant)
            for job in estimate.jobs
        ],
        "remaining": estimate.remaining,
        "rate": estimate.rate,
    }))


def _authorize(job: SynthesisJob, estimate: Estimate) -> None:
    if _signature(estimate) != job.signature:
        raise TakeError("Synthesis inputs or budget changed. Review a new estimate.")


def _job(library: TakeLibrary, episode_id: str, review_id: str) -> SynthesisJob:
    job = library.studio_jobs.get(episode_id, review_id)
    if job is None:
        raise StudioError(404, "synthesis_not_found", "This synthesis review is absent from the episode.")
    return job


def _status(job: SynthesisJob) -> SynthesisStatus:
    return SynthesisStatus(id=job.id, status=job.status, message=job.message)


def _try_lock(root: Path) -> BinaryIO | None:
    handle = state_path(root, "studio-synthesis.lock").open("a+b")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    except OSError:
        handle.close()
        raise
    return handle


class StudioSynthesis:
    def __init__(self, audio: EpisodeAudio):
        self.audio = audio

    def outstanding(self, project_id: str) -> list[SynthesisRequest]:
        root = self.audio.workspace.project_dir(project_id)
        check_state(root)
        if not state_path(root, "state.sqlite3").exists():
            return []
        return [
            SynthesisRequest(
                id=row.id, episode=row.episode, line_id=row.line_id, submitted_at=row.submitted_at,
                estimated_credits=row.estimated_credits, reported_credits=row.reported_credits,
                provider_request_id=row.provider_request_id, take_id=row.take_id,
            )
            for row in pending_synthesis(root)
        ]

    def settle(
        self, project_id: str, request_id: int, confirmation: CreditConfirmation,
    ) -> SynthesisSettlement:
        root = self.audio.workspace.project_dir(project_id)
        check_state(root)
        if not state_path(root, "state.sqlite3").exists():
            raise StudioError(404, "synthesis_request_not_found", "This project has no synthesis requests.")
        lock = _try_lock(root)
        if lock is None:
            raise StudioError(409, "synthesis_busy", "Another Studio synthesis job is running in this project.")
        with lock:
            take_id = reconcile_synthesis(root, confirmation.episode, request_id, confirmation.confirmed_credits)
        return SynthesisSettlement(confirmed_credits=confirmation.confirmed_credits, take_id=take_id)

    def review(self, project_id: str, episode_id: str, request: SynthesisReview) -> SynthesisQuote:
        with self.audio.compilation(project_id, episode_id, request.revision) as compilation:
            estimate = estimate_synthesis(compilation, line_id=request.line_id, variants=request.variants)
            issue = None
            try:
                validate_synthesis(estimate, max(1, estimate.credits or 0), line_id=request.line_id)
            except TakeError as exc:
                issue = str(exc)
            job = SynthesisJob(
                uuid4().hex, episode_id, request.revision, request.line_id, request.variants, _signature(estimate),
            )
            with TakeLibrary.open(compilation.project_root) as library:
                library.studio_jobs.add(job)
            price = estimate.price
            return SynthesisQuote(
                id=job.id, credits=estimate.credits, remaining=estimate.remaining,
                lines=[ReviewLine(
                    id=item.line.id, variants=item.variants,
                    credits=item.credits_per_variant * item.variants if item.credits_per_variant is not None else None,
                ) for item in estimate.jobs],
                price=str(price[0]) if price else None, currency=price[1] if price else None, issue=issue,
            )

    def start(
        self, project_id: str, episode_id: str, review_id: str, cap: int, background: BackgroundTasks,
    ) -> SynthesisStatus:
        # Keep the project-wide Studio lock until the worker has persisted its outcome.
        root = self.audio.workspace.project_dir(project_id)
        check_state(root)
        with TakeLibrary.open(root) as library:
            job = _job(library, episode_id, review_id)
        if job.status != "review":
            return self.status(project_id, episode_id, review_id)

        with self.audio.compilation(project_id, episode_id, job.revision) as compilation:
            with TakeLibrary.open(root) as library:
                current = _job(library, episode_id, review_id)
            if current.status != "review":
                return _status(current)
            estimate = estimate_synthesis(compilation, line_id=job.line_id, variants=job.variants)
            _authorize(job, estimate)
            validate_synthesis(estimate, cap, line_id=job.line_id)
            if not estimate.jobs:
                raise StudioError(409, "no_synthesis_needed", "No lines need synthesis.")
            lock = _try_lock(root)
            if lock is None:
                raise StudioError(409, "synthesis_busy", "Another Studio synthesis job is running in this project.")
            try:
                with TakeLibrary.open(root) as library:
                    library.studio_jobs.update(job.id, "running")
                background.add_task(self._run, project_id, job, cap, root, lock)
            except BaseException:
                lock.close()
                raise
            return SynthesisStatus(id=job.id, status="running", message=None)

    def _run(self, project_id: str, job: SynthesisJob, cap: int, root: Path, lock: BinaryIO) -> None:
        with lock:
            try:
                with self.audio.compilation(project_id, job.episode, job.revision) as compilation:
                    pass
                result = run_paid_synthesis(
                    compilation, max_credits=cap, line_id=job.line_id, variants=job.variants,
                    authorize=lambda estimate: _authorize(job, estimate),
                    cancelled=lambda library: _job(library, job.episode, job.id).status == "cancelling",
                )
                status = "cancelled" if result.cancelled else "completed"
                count = len(result.takes)
                noun = "take" if count == 1 else "takes"
                message = f"Generated {count} {noun} using {result.reported_credits} credits."
                if result.cancelled:
                    message = f"Synthesis cancelled. {message}"
            except (TakeError, StudioError) as exc:
                status, message = "failed", str(exc)
            except Exception:
                logger.exception("Studio synthesis failed")
                status, message = "failed", "Synthesis stopped. Check the project and spend ledger before reviewing it again."
            with TakeLibrary.open(root) as library:
                library.studio_jobs.update(job.id, status, message)

    def status(self, project_id: str, episode_id: str, review_id: str) -> SynthesisStatus:
        root = self.audio.workspace.project_dir(project_id)
        check_state(root)
        with TakeLibrary.open(root) as library:
            job = _job(library, episode_id, review_id)
            if job.status in ("running", "cancelling") and (lock := _try_lock(root)) is not None:
                with lock:
                    library.studio_jobs.update(
                        job.id, "failed", "The Studio stopped during synthesis. Review the spend ledger before retrying.",
                    )
                job = _job(library, episode_id, review_id)
            return _status(job)

    def cancel(self, project_id: str, episode_id: str, review_id: str) -> SynthesisStatus:
        root = self.audio.workspace.project_dir(project_id)
        check_state(root)
        with TakeLibrary.open(root) as library:
            job = _job(library, episode_id, review_id)
            if job.status == "running":
                library.studio_jobs.update(job.id, "cancelling")
            return _status(_job(library, episode_id, review_id))
