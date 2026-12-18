import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { QCReport, RenderJob, RenderKind, Scene } from "./api";
import { ErrorMessage, errorMessage } from "./components";

const active = (job: RenderJob) => ["queued", "running", "cancelling"].includes(job.status);

function jobName(job: RenderJob) {
  if (job.kind === "scene") return `Scene preview · ${job.scene_id}`;
  return job.kind === "episode" ? "Episode render" : "Release candidate";
}

function QC({ report }: { report: QCReport }) {
  const audio = Object.entries(report.audio ?? {});
  const gaps = report.silence_review?.unexplained_intervals;
  const messages = [...report.qc_errors ?? [], ...report.warnings ?? []];
  if (!audio.length && !gaps && !messages.length) return null;
  const time = (frame: number) => (frame / (report.sample_rate ?? 48000)).toFixed(3);
  return (
    <section className="render-qc" aria-label="Quality control">
      <h3>Quality control</h3>
      {report.duration_seconds !== undefined && <p>Runtime {report.duration_seconds.toFixed(3)} s</p>}
      {!!audio.length && (
        <table>
          <thead><tr><th scope="col">File</th><th scope="col">LUFS</th><th scope="col">dBTP</th></tr></thead>
          <tbody>{audio.map(([name, levels]) => <tr key={name}>
            <th scope="row">{name}</th>
            <td>{levels.integrated_lufs?.toFixed(2) ?? "—"}</td>
            <td>{levels.true_peak_dbtp?.toFixed(2) ?? "—"}</td>
          </tr>)}</tbody>
        </table>
      )}
      {gaps && (gaps.length > 0
        ? <p>Unexplained quiet intervals · {gaps.map(gap => `${time(gap.start_frame)}–${time(gap.end_frame)} s`).join(", ")}</p>
        : <p>No unexplained quiet intervals.</p>)}
      {!!messages.length && <ul>{messages.map((message, index) => <li key={index}>{message}</li>)}</ul>}
    </section>
  );
}

function Approval({ disabled, onApprove }: {
  disabled: boolean;
  onApprove: (reviewer: string, notes: string) => void;
}) {
  const [reviewer, setReviewer] = useState("");
  const [notes, setNotes] = useState("");
  const [listened, setListened] = useState(false);
  return (
    <form onSubmit={event => {
      event.preventDefault();
      if (reviewer.trim() && listened) onApprove(reviewer.trim(), notes.trim());
    }}>
      <fieldset className="form-stack render-approval" disabled={disabled}>
        <label className="field">Listening reviewer
          <input required maxLength={200} value={reviewer} onChange={event => setReviewer(event.target.value)} />
        </label>
        <label className="field">Review notes <small>Optional</small>
          <textarea maxLength={4000} rows={2} value={notes} onChange={event => setNotes(event.target.value)} />
        </label>
        <label className="check-field">
          <input type="checkbox" checked={listened} onChange={event => setListened(event.target.checked)} />
          I reviewed the mix on headphones and a small speaker.
        </label>
        <div className="actions">
          <button type="submit" className="button primary" disabled={!reviewer.trim() || !listened}>Approve mix</button>
        </div>
      </fieldset>
    </form>
  );
}

export function RenderPanel({ project, episode, revision, scenes, canRender, dirty, refresh, onJump }: {
  project: string;
  episode: string;
  revision: string;
  scenes: Scene[];
  canRender: boolean;
  dirty: boolean;
  refresh: number;
  onJump: (cue: string) => void;
}) {
  const [jobs, setJobs] = useState<RenderJob[]>([]);
  const [selected, setSelected] = useState("");
  const [scene, setScene] = useState("");
  const [serial, setSerial] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [readError, setReadError] = useState<string>();
  const pending = useRef(false);
  const sceneId = scenes.find(item => item.id === scene)?.id ?? scenes[0]?.id;
  const running = jobs.find(active);
  const job = jobs.find(item => item.id === selected) ?? running ?? jobs[0];

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    async function load() {
      try {
        const records = await api.renders(project, episode, controller.signal);
        if (!controller.signal.aborted && !pending.current) {
          setJobs(records);
          setReadError(undefined);
        }
        if (!controller.signal.aborted && records.some(active)) timer = window.setTimeout(load, 400);
      } catch (error) {
        if (!controller.signal.aborted) {
          setReadError(errorMessage(error));
          timer = window.setTimeout(load, 3000);
        }
      }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [project, episode, revision, refresh, serial]);

  useEffect(() => {
    const refreshJobs = () => setSerial(value => value + 1);
    window.addEventListener("focus", refreshJobs);
    return () => window.removeEventListener("focus", refreshJobs);
  }, []);

  async function act(action: () => Promise<RenderJob>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    try {
      const updated = await action();
      setJobs(previous => previous.some(item => item.id === updated.id)
        ? previous.map(item => item.id === updated.id ? updated : item)
        : [updated, ...previous]);
      setSelected(updated.id);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      pending.current = false;
      setBusy(false);
      setSerial(value => value + 1);
    }
  }

  function start(kind: RenderKind) {
    return act(() => api.startRender(project, episode, revision, kind, kind === "scene" ? sceneId : undefined));
  }

  const file = (name: string, download = false) => job && api.renderFile(project, episode, job.id, name, download);
  const playable = job?.files.find(name => name === "preview.wav" || name === "preview.mp3");
  const disabled = !canRender || busy || !!running || !sceneId;
  return (
    <section className="panel render-panel" aria-labelledby="render-heading">
      <div className="collection-heading">
        <h2 id="render-heading">Build and release</h2>
        {!!jobs.length && <button className="button quiet compact" type="button"
          onClick={() => setSerial(value => value + 1)}>Refresh renders</button>}
      </div>
      <div className="render-controls">
        <label className="field">Scene to preview
          <select value={sceneId ?? ""} disabled={disabled} onChange={event => setScene(event.target.value)}>
            {!sceneId && <option value="">Add a scene first</option>}
            {scenes.map((item, index) => <option key={item.id} value={item.id}>Scene {index + 1} · {item.id}</option>)}
          </select>
        </label>
        <div className="actions">
          <button className="button secondary" type="button" disabled={disabled} onClick={() => start("scene")}>Preview scene</button>
          <button className="button secondary" type="button" disabled={disabled} onClick={() => start("episode")}>Render episode</button>
          <button className="button secondary" type="button" disabled={disabled} onClick={() => start("release")}>Build release candidate</button>
        </div>
      </div>
      {dirty && <p className="audio-note">Save script changes before rendering or approving a mix.</p>}
      <ErrorMessage message={error ?? readError} />
      {job && (
        <div className="render-result" data-job-id={job.id}>
          {jobs.length > 1 && <label className="field">Recent render jobs
            <select value={job.id} onChange={event => setSelected(event.target.value)}>
              {jobs.map(item => <option key={item.id} value={item.id}>
                {jobName(item)} · {item.outdated ? "Outdated" : item.phase}
              </option>)}
            </select>
          </label>}
          <div className="collection-heading">
            <h3>{jobName(job)}</h3>
            {running && <button type="button" className="button quiet compact"
              disabled={busy || running.status === "cancelling"}
              onClick={() => act(() => api.cancelRender(project, episode, running.id))}>Cancel render</button>}
          </div>
          <p role="status">{job.outdated ? "Outdated render" : job.phase}</p>
          <ErrorMessage message={job.message ?? undefined} />
          {!!job.issues.length && <ul className="render-issues" aria-label="Cue issues">
            {job.issues.map(issue => <li key={issue.cue_id}>
              <a href={`#cue-${issue.cue_id}`} onClick={event => { event.preventDefault(); onJump(issue.cue_id); }}>
                {issue.cue_id}
              </a> · {issue.message}
            </li>)}
          </ul>}
          {playable && <audio key={job.id} controls preload="metadata" src={file(playable)} aria-label={jobName(job)} />}
          {job.files.includes("timeline.json") && <div className="actions">
            <a href={file("timeline.json")} target="_blank" rel="noreferrer">Timeline JSON</a>
            {job.files.includes("qc-report.html") && <a href={file("qc-report.html")} download>QC report HTML</a>}
          </div>}
          <QC report={job.report} />
          {job.build_id && <p className="render-build-id">Build ID <code>{job.build_id}</code></p>}
          {job.build_id && !job.outdated && !job.approved &&
            <Approval key={job.id} disabled={!canRender || busy}
              onApprove={(reviewer, notes) => act(() => api.approveMix(project, episode, job.id, revision, reviewer, notes))} />}
          {job.approved && <div className="actions">
            <p role="status">Mix approved</p>
            {!job.exported && <button type="button" className="button primary" disabled={!canRender || busy}
              onClick={() => act(() => api.exportRelease(project, episode, job.id, revision))}>Export release</button>}
          </div>}
          {job.exported && <details className="release-downloads" open>
            <summary>Release downloads</summary>
            <ul>{job.files.map(name => <li key={name}><a href={file(name, true)} download>{name}</a></li>)}</ul>
          </details>}
        </div>
      )}
    </section>
  );
}
