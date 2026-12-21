import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "./api";
import { ErrorMessage, errorMessage } from "./components";
import { videoApi } from "./video-api";
import type {
  Anchor, Approval, Brief, Clip, Job, Orientation, Plan, Shot, Storyboard, Target, UploadEntry, VideoApi, VideoEvent,
} from "./video-api";

const targets: Target[] = ["youtube", "spotify", "shorts"];
const labels: Record<Target, string> = { youtube: "YouTube", spotify: "Spotify Clips", shorts: "YouTube Shorts" };
const active = (job: Job) => ["queued", "running", "cancelling"].includes(job.status);
const fullCrop = [0, 0, 1, 1];

function timeLabel(seconds: number) {
  return `${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(2).padStart(5, "0")}`;
}

function EventField({ label, value, events, zero, onChange }: {
  label: string; value: Anchor | 0; events: VideoEvent[]; zero?: boolean; onChange: (value: Anchor | 0) => void;
}) {
  const anchor = typeof value === "object" ? value : undefined;
  const eventId = anchor?.event ?? (typeof value === "string" ? value : "");
  return (
    <div className="video-event">
      <label className="field">{label}
        <select value={value === 0 ? "__audio_start__" : eventId} onChange={event => {
          const id = event.target.value;
          onChange(id === "__audio_start__" ? 0 : anchor ? { ...anchor, event: id } : id);
        }}>
          {zero && <option value="__audio_start__">Start of master</option>}
          {!zero && <option value="">Choose an event</option>}
          {eventId && !events.some(event => event.id === eventId) && <option value={eventId}>{eventId}</option>}
          {events.map(event => <option key={event.id} value={event.id}>{event.id} · {(event.text || event.type).slice(0, 105)}</option>)}
        </select>
      </label>
      {value !== 0 && <details>
        <summary>Event point and offset</summary>
        <div className="video-fields">
          <label className="field">Point
            <select value={anchor?.point ?? "start"} onChange={event => onChange({
              event: String(eventId), point: event.target.value === "end" ? "end" : "start", offset_ms: anchor?.offset_ms ?? 0,
            })}><option value="start">Start</option><option value="end">End</option></select>
          </label>
          <label className="field">Offset (ms)
            <input type="number" step={1} value={anchor?.offset_ms ?? 0} onChange={event => onChange({
              event: String(eventId), point: anchor?.point ?? "start", offset_ms: Number(event.target.value),
            })} />
          </label>
        </div>
      </details>}
    </div>
  );
}

function CropFields({ label, value, onChange }: {
  label: string; value?: number[]; onChange: (crop: number[] | undefined) => void;
}) {
  return (
    <fieldset className="video-crop">
      <legend>{label}</legend>
      <label><input type="checkbox" checked={!!value} onChange={event => onChange(event.target.checked ? [...fullCrop] : undefined)} /> Set crop</label>
      {value && <div className="video-fields">
        {["Left", "Top", "Width", "Height"].map((label, index) => (
          <label key={label} className="field">{label}
            <input type="number" min={0} max={1} step="any" value={value[index]} onChange={event => {
              const crop = [...value];
              crop[index] = Number(event.target.value);
              onChange(crop);
            }} />
          </label>
        ))}
      </div>}
    </fieldset>
  );
}

function Shots({ plan, base, events, api, onChange, seek }: {
  plan: Plan; base: Storyboard; events: VideoEvent[]; api: VideoApi; onChange: (plan: Plan) => void; seek: (id: string) => void;
}) {
  const [selected, setSelected] = useState("");
  const index = Math.max(0, plan.shots.findIndex(shot => shot.id === selected));
  const shot = plan.shots[index];
  const images = base.status?.images ?? [];
  const selectedImage = images.find(image => image.id === shot?.image);
  const [left = 0, top = 0, width = 1, height = 1] = shot?.portrait_crop ?? [];
  const eventId = typeof shot?.at === "object" ? shot.at.event : shot?.at;
  const text = events.find(event => event.id === eventId)?.text;

  function update(patch: Partial<Shot>) {
    if (patch.id !== undefined) setSelected(patch.id);
    onChange({ ...plan, shots: plan.shots.map((item, position) => position === index ? { ...item, ...patch } : item) });
  }

  return <>
    <div className="video-shot-grid">
      {plan.shots.map((item, position) => {
        const image = images.find(image => image.id === item.image);
        const timing = base.status?.shots.find(timed => timed.id === item.id);
        return <button key={position} className="video-shot" type="button" aria-pressed={position === index}
          onClick={() => { setSelected(item.id); seek(item.id); }}>
          {image?.selected && <img loading="lazy" src={api.link(["images", image.id, image.selected])} alt="" />}
          <span>{item.id} · {item.image}</span>
          {timing && base.status && <small>{timeLabel(timing.start_frame / base.status.sample_rate)}</small>}
        </button>;
      })}
    </div>
    {shot && <>
      <div className="video-fields">
        <label className="field">Shot ID<input value={shot.id} onChange={event => update({ id: event.target.value })} /></label>
        <label className="field">Image ID<input value={shot.image} onChange={event => update({ image: event.target.value })} /></label>
        <label className="field">Portrait image ID
          <input value={shot.portrait_image ?? ""} onChange={event => update({ portrait_image: event.target.value || undefined })} />
        </label>
        <label className="field">Motion<select value={shot.motion} onChange={event => update({ motion: event.target.value as Shot["motion"] })}>
          <option value="hold">Hold</option><option value="push_in">Push in</option><option value="pan">Pan</option>
        </select></label>
      </div>
      <EventField label="Shot anchor" value={shot.at} events={events} zero onChange={at => update({ at })} />
      {text && <p>{text}</p>}
      <label className="field">Illustration direction
        <textarea rows={2} value={shot.description ?? ""} onChange={event => update({ description: event.target.value || undefined })} />
      </label>
      <CropFields label="Portrait crop" value={shot.portrait_crop} onChange={portrait_crop => update({ portrait_crop })} />
      <CropFields label="Start crop" value={shot.start_crop} onChange={start_crop => update({ start_crop })} />
      {shot.motion !== "hold" && <CropFields label="End crop" value={shot.end_crop} onChange={end_crop => update({ end_crop })} />}
      {selectedImage?.selected && shot.portrait_crop && (
        <div className="video-crop-image">
          <img src={api.link(["images", selectedImage.id, selectedImage.selected])} alt="Portrait crop on selected illustration" />
          <span aria-hidden="true" style={{
            left: `${left * 100}%`, top: `${top * 100}%`,
            width: `${width * 100}%`, height: `${height * 100}%`,
          }} />
        </div>
      )}
    </>}
    <div className="actions">
      <button className="button secondary" onClick={() => {
        let number = plan.shots.length + 1;
        while (plan.shots.some(item => item.id === `shot-${number}`)) number += 1;
        const id = `shot-${number}`;
        const start = base.status?.shots.find(item => item.id === shot?.id)?.start_frame ?? 0;
        const at = shot ? (events.find(event => event.start_frame > start)?.id ?? "") : plan.range?.from ?? 0;
        const shots = [...plan.shots];
        shots.splice(shot ? index + 1 : 0, 0, { id, at, image: id, motion: "hold" });
        onChange({ ...plan, shots });
        setSelected(id);
      }}>{shot ? "Insert shot after selection" : "Add shot"}</button>
      {shot && <button className="button quiet" onClick={() => {
        onChange({ ...plan, thumbnail_shot: plan.thumbnail_shot === shot.id ? undefined : plan.thumbnail_shot,
          shots: plan.shots.filter((_, position) => index !== position) });
      }}>Remove shot {shot.id}</button>}
      <label className="field">YouTube thumbnail
        <select value={plan.thumbnail_shot ?? ""} onChange={event => onChange({ ...plan, thumbnail_shot: event.target.value || undefined })}>
          <option value="">First shot</option>{plan.shots.map((item, position) => <option key={position}>{item.id}</option>)}
        </select>
      </label>
    </div>
  </>;
}

function Clips({ plan, events, onChange }: { plan: Plan; events: VideoEvent[]; onChange: (plan: Plan) => void }) {
  function update(index: number, patch: Partial<Clip>) {
    onChange({ ...plan, clips: plan.clips.map((clip, position) => position === index ? { ...clip, ...patch } : clip) });
  }
  return <>
    {plan.clips.map((clip, index) => <fieldset key={index} className="video-clip">
      <legend>Clip {clip.id}</legend>
      <label className="field">Clip ID<input value={clip.id} onChange={event => update(index, { id: event.target.value })} /></label>
      <EventField label="Start event" value={clip.from} events={events} zero onChange={from => update(index, { from })} />
      <EventField label="End event" value={clip.until} events={events} onChange={until => { if (until !== 0) update(index, { until }); }} />
      <div className="actions">
        {(["spotify", "shorts"] as const).map(target => <label key={target}>
          <input type="checkbox" checked={clip.targets.includes(target)} onChange={event => update(index, {
            targets: event.target.checked ? [...clip.targets, target] : clip.targets.filter(item => item !== target),
          })} /> {labels[target]}
        </label>)}
        <label><input type="checkbox" checked={clip.captions === "burned_in"} onChange={event =>
          update(index, { captions: event.target.checked ? "burned_in" : "none" })} /> Burn in captions</label>
        <button className="button quiet" onClick={() => onChange({
          ...plan, clips: plan.clips.filter((_, position) => index !== position),
        })}>Remove clip</button>
      </div>
    </fieldset>)}
    <button className="button secondary" disabled={events.length < 2} onClick={() => {
      let number = plan.clips.length + 1;
      while (plan.clips.some(clip => clip.id === `clip-${number}`)) number += 1;
      onChange({ ...plan, clips: [...plan.clips, {
        id: `clip-${number}`, from: events[0]!.id, until: events[1]!.id, targets: ["spotify", "shorts"], captions: "burned_in",
      }] });
    }}>Add clip</button>
  </>;
}

function Artwork({ base, api, disabled, onUpdate }: {
  base: Storyboard; api: VideoApi; disabled: boolean; onUpdate: (view: Storyboard) => void;
}) {
  const [uploads, setUploads] = useState<{ file: File; image: string }[]>([]);
  const [source, setSource] = useState("");
  const [rights, setRights] = useState("");
  const [scope, setScope] = useState<UploadEntry["rights_scope"]>("review");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [outcomes, setOutcomes] = useState<string[]>([]);

  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError(undefined);
    try { await operation(); } catch (error) { setError(errorMessage(error)); } finally { setBusy(false); }
  }

  return <section className="panel video-section">
    <h2>Illustrations</h2>
    <ErrorMessage message={error} />
    <fieldset className="video-fields" disabled={disabled || busy}>
      <label className="field">Image files
        <input type="file" accept="image/png,image/jpeg" multiple onChange={event => {
          setOutcomes([]);
          setUploads(Array.from(event.target.files ?? []).map(file => {
            const id = file.name.replace(/\.[^.]+$/, "");
            return { file, image: Object.hasOwn(base.orientations ?? {}, id) ? id : "" };
          }));
        }} />
      </label>
      {uploads.map(({ file, image }, index) => <label key={index} className="field">{file.name}
        <select value={image} onChange={event => setUploads(uploads.map((item, position) =>
          position === index ? { ...item, image: event.target.value } : item))}>
          <option value="">Choose an illustration ID</option>
          {Object.entries(base.orientations ?? {}).map(([id, orientation]) => <option value={id} key={id}>{id} · {orientation}</option>)}
        </select>
      </label>)}
      {!!uploads.length && <>
        <label className="field">Source<input value={source} onChange={event => setSource(event.target.value)} /></label>
        <label className="field">Rights<input value={rights} onChange={event => setRights(event.target.value)} /></label>
        <label className="field">Rights scope<select value={scope} onChange={event => setScope(event.target.value as UploadEntry["rights_scope"])}>
          <option value="review">Local review</option><option value="release">Release rights confirmed</option>
        </select></label>
        <button className="button primary" disabled={uploads.length > 100 || uploads.some(item => !item.image)} onClick={() => void run(async () => {
          const entries: UploadEntry[] = [];
          for (const { file, image } of uploads) {
            const orientation = base.orientations?.[image];
            if (!orientation) throw new Error(`Choose an illustration ID for ${file.name}.`);
            const uploaded = await api.upload(file);
            entries.push({ id: image, file: uploaded.id, orientation,
              source: source.trim() || undefined, rights: rights.trim() || undefined, rights_scope: scope });
          }
          const result = await api.import(base.revision, entries);
          setOutcomes(result.results.map(item => [item.image_id, item.outcome, item.detail].filter(Boolean).join(" · ")));
          onUpdate(result.storyboard);
          setUploads([]);
        })}>Import batch</button>
      </>}
    </fieldset>
    {!!outcomes.length && <ul aria-label="Import results">{outcomes.map((item, index) => <li key={index}>{item}</li>)}</ul>}
    <div className="video-version-grid">
      {base.status?.images.filter(image => image.versions.length > 1).map(image => <details key={image.id}>
        <summary>{image.id} · {image.versions.length} versions</summary>
        <div className="video-fields">
          {image.versions.map(digest => <div key={digest}>
            <img src={api.link(["images", image.id, digest])} alt={`${image.id} ${digest.slice(0, 12)}`} loading="lazy" />
            <button className="button secondary compact" disabled={disabled || busy || digest === image.selected}
              onClick={() => void run(async () => onUpdate(await api.select(base.revision, image.id, digest)))}>
              {digest === image.selected ? "Selected" : "Select"} · {digest.slice(0, 12)}
            </button>
          </div>)}
        </div>
      </details>)}
    </div>
  </section>;
}

export function VideoEditor({ project, episode, onDirty }: {
  project: string; episode: string; onDirty: (dirty: boolean) => void;
}) {
  const api = useMemo(() => videoApi(project, episode), [project, episode]);
  const [base, setBase] = useState<Storyboard>();
  const [plan, setPlan] = useState<Plan>();
  const [yaml, setYaml] = useState<string>();
  const [disk, setDisk] = useState<Storyboard>();
  const [sources, setSources] = useState<Awaited<ReturnType<VideoApi["sources"]>>>();
  const [sourceId, setSourceId] = useState("");
  const [events, setEvents] = useState<VideoEvent[]>([]);
  const [references, setReferences] = useState<string[]>([]);
  const [brief, setBrief] = useState<Brief>();
  const [error, setError] = useState<string>();
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [jobId, setJobId] = useState("");
  const [fileChoice, setFileChoice] = useState("");
  const [captionGuide, setCaptionGuide] = useState(false);
  const [approval, setApproval] = useState<Approval>();
  const [approvalIssue, setApprovalIssue] = useState<string>();
  const [reviewer, setReviewer] = useState("");
  const [orientation, setOrientation] = useState<Orientation>("landscape");
  const [clip, setClip] = useState("");
  const [rangeStart, setRangeStart] = useState<Anchor | 0>(0);
  const [rangeEnd, setRangeEnd] = useState<Anchor>();
  const [exportTargets, setExportTargets] = useState<Target[]>(["youtube"]);
  const video = useRef<HTMLVideoElement>(null);
  const dirty = yaml !== undefined || plan !== undefined;

  function adopt(view: Storyboard) {
    setBase(view);
    setPlan(undefined);
    setYaml(undefined);
    setDisk(undefined);
    if (view.plan) setSourceId(view.plan.audio_build_id);
  }

  useEffect(() => {
    onDirty(dirty);
    if (!dirty) return;
    function leave(event: BeforeUnloadEvent) { event.preventDefault(); }
    window.addEventListener("beforeunload", leave);
    return () => { window.removeEventListener("beforeunload", leave); onDirty(false); };
  }, [dirty, onDirty]);

  useEffect(() => {
    let disposed = false;
    api.storyboard().then(view => { if (!disposed) adopt(view); }).catch(error => { if (!disposed) setError(errorMessage(error)); });
    api.sources().then(result => { if (!disposed) setSources(result); }).catch(error => { if (!disposed) setError(errorMessage(error)); });
    return () => { disposed = true; };
  }, [api]);

  useEffect(() => {
    if (!sourceId) return;
    const controller = new AbortController();
    api.events(sourceId, controller.signal).then(result => setEvents(result.events)).catch(error => {
      if (!controller.signal.aborted) { setEvents([]); setError(errorMessage(error)); }
    });
    return () => controller.abort();
  }, [api, sourceId]);

  useEffect(() => {
    const controller = new AbortController();
    let timeout: ReturnType<typeof setTimeout>;
    async function refreshJobs() {
      try {
        const records = await api.jobs(controller.signal);
        if (!controller.signal.aborted) setJobs(records);
      } catch (error) {
        if (!controller.signal.aborted) setError(errorMessage(error));
      } finally {
        if (!controller.signal.aborted) timeout = setTimeout(refreshJobs, 1_500);
      }
    }
    void refreshJobs();
    return () => { controller.abort(); clearTimeout(timeout); };
  }, [api]);

  const selectedJob = jobs.find(job => job.id === jobId) ?? jobs[0];
  const files = selectedJob?.files ?? [];
  const movies = files.filter(name => name.endsWith(".mp4"));
  const movie = movies.includes(fileChoice) ? fileChoice : movies.find(name => name === "youtube.mp4") ?? movies[0];
  const report = movie && selectedJob?.report?.targets ? selectedJob.report.targets[movie.slice(0, -4)] : selectedJob?.report;
  const candidate = selectedJob?.kind === "build" ? selectedJob.output : undefined;
  const draft = plan ?? base?.plan;

  useEffect(() => {
    setApproval(undefined);
    setApprovalIssue(undefined);
    if (!candidate) return;
    const controller = new AbortController();
    api.approval(candidate, controller.signal).then(setApproval).catch(error => {
      if (!controller.signal.aborted) setApprovalIssue(errorMessage(error));
    });
    return () => controller.abort();
  }, [api, candidate, base?.revision, base?.status]);

  function seek(id: string) {
    const shot = report?.shots?.find(item => item.id === id);
    if (video.current && shot && report) video.current.currentTime = shot.first_video_frame / report.fps;
  }

  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError(undefined);
    setStatus("");
    try {
      await operation();
    } catch (error) {
      setError(errorMessage(error));
      if (error instanceof ApiError && error.code === "revision_conflict") {
        try { setDisk(await api.storyboard()); } catch (refreshError) { setError(errorMessage(refreshError)); }
      }
    } finally { setBusy(false); }
  }

  function recordJob(job: Job) {
    setJobs(old => [job, ...old.filter(item => item.id !== job.id)]);
    setJobId(job.id);
  }

  const root = `#project/${project}`;
  if (!base) return <><a href={root}>← Back to project</a><ErrorMessage message={error} />
    {!error && <p role="status">Opening video…</p>}</>;

  return <>
    <a className="script-back" href={root}>← Back to project</a>
    <nav className="project-nav" aria-label="Episode pages"><a href={`${root}/${episode}`}>Script</a>
      <a href={`${root}/${episode}/video`} aria-current="page">Video</a></nav>
    <header className="page-header project-header">
      <div><h1>{sources?.sources.find(item => item.id === base.plan?.audio_build_id)?.title ?? episode}</h1>
        <p>Video · {episode}</p></div>
      <p className="save-status" role="status">{status || (dirty ? "Unsaved changes" : "")}</p>
    </header>
    <ErrorMessage message={error} />
    {disk && <section className="panel video-section">
      <h2>Storyboard changed on disk</h2>
      <div className="script-comparison">
        <label className="field">When opened<textarea readOnly rows={8} value={base.yaml ?? ""} /></label>
        <label className="field">On disk<textarea readOnly rows={8} value={disk.yaml ?? ""} /></label>
      </div>
      <div className="actions">
        <button className="button secondary" onClick={() => { adopt(disk); setError(undefined); }}>Load disk version</button>
        {dirty && <button className="button secondary" onClick={() => {
          setBase(disk); setDisk(undefined); setError(undefined);
        }}>Keep my draft</button>}
      </div>
    </section>}
    <section className="panel video-section">
      <h2>Audio source</h2>
      <div className="video-fields">
        <label className="field">Verified audio release
          <select value={sourceId} onChange={event => { setEvents([]); setSourceId(event.target.value); }}>
            <option value="">Choose a release</option>
            {sources?.sources.map(source => <option key={source.id} value={source.id}>
              {source.title} · {timeLabel(source.duration)} · {source.id.slice(0, 12)}
            </option>)}
          </select>
        </label>
        <button className="button secondary" disabled={busy || !sourceId || yaml !== undefined || sourceId === draft?.audio_build_id}
          onClick={() => setPlan(draft ? { ...draft, audio_build_id: sourceId } :
            { schema_version: 1, episode, audio_build_id: sourceId, shots: [], clips: [] })}>
          {draft ? "Use audio release in draft" : "Create storyboard"}
        </button>
        <button className="button secondary" disabled={busy || !sourceId}
          onClick={() => void run(async () => setBrief(await api.brief(base.revision, sourceId, references)))}>
          Prepare ChatGPT brief
        </button>
      </div>
      {sources && !sources.sources.length && <p>Export an approved audio release to use it in a storyboard.</p>}
      {sources?.rejected.map(item => <p key={item.build_id}>{item.build_id.slice(0, 12)} · {item.reason}</p>)}
      {sources && !!Object.keys(sources.references).length && <details><summary>Brief reference images</summary>
        <div className="video-fields">{Object.entries(sources.references).map(([id, description]) => <label key={id}>
          <input type="checkbox" checked={references.includes(id)} onChange={event => setReferences(event.target.checked ?
            [...references, id] : references.filter(item => item !== id))} /> {id} · {description}
        </label>)}</div>
      </details>}
      {brief && <div className="actions">{brief.files.map(name => <a key={name}
        href={api.link(["brief", brief.id, ...name.split("/")])}>{name}</a>)}</div>}
    </section>
    <section className="panel video-section">
      <div className="collection-heading"><h2>Storyboard</h2>
        <div className="actions">
          <button className="button secondary" disabled={busy || !!plan} onClick={() => setYaml(base.yaml ?? "")}>Edit YAML</button>
          <label className="field">Import storyboard YAML
            <input type="file" accept=".yaml,.yml" disabled={busy || dirty} onChange={event => {
              const file = event.target.files?.[0];
              if (file) void run(async () => setYaml(await file.text()));
            }} />
          </label>
          <button className="button secondary" disabled={busy || dirty} onClick={() => void run(async () => adopt(await api.storyboard()))}>
            Reload from disk
          </button>
        </div>
      </div>
      <ErrorMessage message={base.issue ?? undefined} />
      {yaml !== undefined ? <label className="field">Storyboard YAML
        <textarea className="video-yaml" rows={14} value={yaml} onChange={event => setYaml(event.target.value)} />
      </label> : draft && <fieldset className="form-stack" disabled={busy}>
        {sourceId !== draft.audio_build_id && <p>Apply the selected audio release to edit anchors against its events.</p>}
        <Shots plan={draft} base={base} events={sourceId === draft.audio_build_id ? events : []}
          api={api} onChange={setPlan} seek={seek} />
        <details><summary>Vertical clips</summary><Clips plan={draft} events={sourceId === draft.audio_build_id ? events : []} onChange={setPlan} /></details>
      </fieldset>}
      {dirty && <div className="actions">
        <button className="button primary" disabled={busy || !!disk} onClick={() => void run(async () => {
          adopt(await api.save(base.revision, yaml !== undefined ? { yaml } : { plan: plan! }));
          setStatus("Storyboard saved and validated.");
        })}>Save storyboard</button>
        <button className="button quiet" onClick={() => { setDisk(undefined); adopt(base); }}>Discard draft</button>
      </div>}
      {!!base.status?.gaps.length && <details><summary>{base.status.gaps.length} artwork issues</summary><ul>
        {base.status.gaps.map((gap, index) => <li key={index}>{[gap.shot, gap.image, ...gap.clips, gap.detail].filter(Boolean).join(" · ")}</li>)}
      </ul></details>}
      {!!base.status?.warnings.length && <ul>{base.status.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
    </section>
    {base.plan && <Artwork base={base} api={api} disabled={dirty || !!disk} onUpdate={adopt} />}
    <section className="panel video-section">
      <h2>Render and review</h2>
      <fieldset className="form-stack" disabled={dirty || !!disk || busy || !base.plan?.shots.length || jobs.some(active)}>
        <div className="video-fields">
          <label className="field">Preview orientation
            <select value={orientation} onChange={event => setOrientation(event.target.value as Orientation)}>
              <option value="landscape">Landscape (16:9)</option><option value="portrait">Portrait (9:16)</option>
            </select>
          </label>
          <label className="field">Clip
            <select aria-label="Clip" value={clip} onChange={event => { setClip(event.target.value); if (event.target.value) setOrientation("portrait"); }}>
              <option value="">Storyboard range</option>
              {base.plan?.clips.map(item => <option key={item.id}>{item.id}</option>)}
            </select>
          </label>
          {!clip && sourceId === base.plan?.audio_build_id && events.length > 0 && <details>
            <summary>Custom preview range</summary>
            <EventField label="Preview from" value={rangeStart} events={events} zero onChange={setRangeStart} />
            <EventField label="Preview until" value={rangeEnd ?? ""} events={events} onChange={value => {
              setRangeEnd(value === 0 || !value ? undefined : value);
            }} />
          </details>}
        </div>
        <button className="button secondary" onClick={() => void run(async () => recordJob(await api.render({
          revision: base.revision, kind: "preview", orientation, clip: clip || undefined,
          span: !clip && rangeEnd ? { from: rangeStart, until: rangeEnd } : undefined,
        })))}>Render preview</button>
        <div className="actions" aria-label="Export targets">
          {targets.map(target => <label key={target}>
            <input type="checkbox" checked={exportTargets.includes(target)} onChange={event => setExportTargets(event.target.checked ?
              [...exportTargets, target] : exportTargets.filter(item => item !== target))} /> {labels[target]}
          </label>)}
          <button className="button primary" disabled={!exportTargets.length} onClick={() => void run(async () => recordJob(await api.render({
            revision: base.revision, kind: "build", targets: exportTargets,
            clip: exportTargets.some(target => target !== "youtube") ? clip || undefined : undefined,
          })))}>Build candidate</button>
        </div>
      </fieldset>
      {!!jobs.length && <label className="field">Render jobs
        <select value={selectedJob?.id ?? ""} onChange={event => { setJobId(event.target.value); setFileChoice(""); }}>
          {jobs.map(job => <option key={job.id} value={job.id}>{job.kind} · {job.phase} · {(job.output ?? job.id).slice(0, 12)}</option>)}
        </select>
      </label>}
      {selectedJob && <p role="status">{selectedJob.phase}{selectedJob.message && ` · ${selectedJob.message}`}</p>}
      {selectedJob && active(selectedJob) && <button className="button secondary" disabled={busy || selectedJob.status === "cancelling"}
        onClick={() => void run(async () => recordJob(await api.cancel(selectedJob.id)))}>Cancel render</button>}
      {selectedJob && movie && <>
        {movies.length > 1 && <label className="field">Playback
          <select aria-label="Playback" value={movie} onChange={event => setFileChoice(event.target.value)}>{movies.map(name => <option key={name}>{name}</option>)}</select>
        </label>}
        {report?.orientation === "portrait" && <label>
          <input type="checkbox" checked={captionGuide} onChange={event => setCaptionGuide(event.target.checked)} /> Show caption area
        </label>}
        <div className={`video-playback ${report?.orientation === "portrait" ? "portrait" : ""}`}>
          <video ref={video} className="video-player" controls preload="metadata"
            src={api.link(["artifacts", selectedJob.id, movie])}>
            {report?.orientation === "landscape" && files.includes("subtitles.srt") && <track kind="captions"
              label="Episode captions" src={api.link(["artifacts", selectedJob.id, "captions.vtt"])} />}
          </video>
          {captionGuide && report?.orientation === "portrait" && <div className="video-caption-guide" aria-hidden="true" />}
        </div>
        <div className="actions">
          {files.filter(name => !name.endsWith(".mp4")).map(name => <a key={name} href={api.link(["artifacts", selectedJob.id, name])}>{name}</a>)}
        </div>
        {!!report?.warnings?.length && <ul>{report.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
      </>}
      <ErrorMessage message={approvalIssue} />
      {candidate && approval && <>
        {approval.rights_issues.length > 0 && <p>Release rights or provenance require review for {approval.rights_issues.join(", ")}.</p>}
        {approval.approval ? <p>Approved by {approval.approval.reviewer}</p> :
          <fieldset className="video-fields" disabled={busy || dirty || !!disk || !!approval.rights_issues.length}>
            <label className="field">Reviewer<input value={reviewer} onChange={event => setReviewer(event.target.value)} /></label>
            <button className="button primary" disabled={!reviewer.trim()} onClick={() => void run(async () =>
              setApproval(await api.approve(base.revision, candidate, reviewer.trim())))}>Approve watched candidate</button>
          </fieldset>}
        {approval.approval && <button className="button primary" disabled={busy || dirty || !!disk} onClick={() => void run(async () =>
          setApproval(await api.release(base.revision, candidate)))}>Export approved package</button>}
        <div className="actions">{approval.downloads.map(name => <a key={name}
          href={api.link(["releases", candidate, ...name.split("/")])}>{name}</a>)}</div>
      </>}
    </section>
  </>;
}
