import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type { Cue, EffectRequest, EpisodeScript, FieldIssue, Production } from "./api";
import { AudioEditor } from "./audio-editor";
import { assetIdFromFilename, ErrorMessage, errorMessage } from "./components";
import { EffectEditor } from "./effect-editor";
import { RenderPanel } from "./render-panel";
import { IssueList, moved, sceneKeys, SceneEditor } from "./script-fields";
import { SynthesisEditor } from "./synthesis-editor";
import type { ReviewTarget } from "./synthesis-editor";

type ImportFormat = "markdown" | "yaml";
type Conflict = { disk?: EpisodeScript; error?: string };

function ImportPanel({ format, replacing, onImport, onCancel }: {
  format: ImportFormat;
  replacing: boolean;
  onImport: (text: string, markdown?: string) => Promise<void>;
  onCancel: () => void;
}) {
  const name = format === "markdown" ? "Markdown" : "YAML";
  const [text, setText] = useState("");
  const [companion, setCompanion] = useState<string>();
  const [reading, setReading] = useState(false);
  const [fields, setFields] = useState<FieldIssue[]>([]);
  const [error, setError] = useState<string>();

  async function load(file: File | undefined, setContent: (value: string) => void) {
    if (!file) return;
    setFields([]);
    setError(undefined);
    if (file.size > 2 * 1024 * 1024) {
      setError("Script source must be 2 MiB or smaller.");
      return;
    }
    setReading(true);
    try {
      setContent(new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer()));
    } catch {
      setError("Could not read the file as UTF-8.");
    } finally {
      setReading(false);
    }
  }

  async function submit() {
    setFields([]);
    setError(undefined);
    try {
      await onImport(text, companion);
    } catch (error) {
      if (error instanceof ApiError && error.fields.length) setFields(error.fields);
      else setError(errorMessage(error));
    }
  }

  return (
    <fieldset className="inline-form form-stack" disabled={reading}>
      {replacing && <p>Importing replaces the draft. The saved script stays on disk until you save.</p>}
      {format === "markdown" && <p>Start dialogue with a bold speaker label such as <code>**Narrator:**</code>.</p>}
      <label className="field">
        <span>{name} file</span>
        <input type="file" accept={format === "markdown" ? ".md,.markdown,text/markdown" : ".yaml,.yml"}
          onChange={event => {
            void load(event.target.files?.[0], setText);
            event.target.value = "";
          }} />
      </label>
      <label className="field">
        <span>{name} source</span>
        <textarea value={text} rows={6} onChange={event => { setText(event.target.value); setFields([]); }} />
      </label>
      {format === "yaml" && <label className="field">
        <span>Companion Markdown file</span>
        <small>Include the source if the YAML references Markdown lines.</small>
        <input type="file" accept=".md,.markdown,text/markdown"
          onChange={event => {
            setCompanion(undefined);
            void load(event.target.files?.[0], setCompanion);
          }} />
      </label>}
      <IssueList issues={fields} />
      <ErrorMessage message={error} />
      <div className="actions">
        <button type="button" className="button secondary" onClick={submit} disabled={!text.trim()}>Import into draft</button>
        <button type="button" className="button quiet" onClick={onCancel}>Cancel import</button>
      </div>
    </fieldset>
  );
}

function DiskScript({ source }: { source: string | null }) {
  return source === null ? <p>No script file.</p> : <pre>{source}</pre>;
}

function ScriptEditor({ initial, project, episode, onDirty }: {
  initial: EpisodeScript;
  project: string;
  episode: string;
  onDirty: (dirty: boolean) => void;
}) {
  const [base, setBase] = useState(initial);
  const [draft, setDraft] = useState(initial.production);
  const [markdown, setMarkdown] = useState<string>();
  const [format, setFormat] = useState<ImportFormat>();
  const [fields, setFields] = useState(initial.issues);
  const [error, setError] = useState<string>();
  const [status, setStatus] = useState("");
  const [conflict, setConflict] = useState<Conflict>();
  const [busy, setBusy] = useState(false);
  const [audioCue, setAudioCue] = useState<Cue>();
  const [effectCue, setEffectCue] = useState<string>();
  const [waveformCues, setWaveformCues] = useState<string[]>([]);
  const [playingCue, setPlayingCue] = useState<string>();
  const [seek, setSeek] = useState<{ id: string }>();
  const [review, setReview] = useState<ReviewTarget>();
  const [takeRefresh, setTakeRefresh] = useState(0);
  const refreshTakes = useCallback(() => setTakeRefresh(value => value + 1), []);
  const pending = useRef(false);
  const conflictHeading = useRef<HTMLHeadingElement>(null);
  const dirty = draft !== base.production;

  useEffect(() => {
    onDirty(dirty);
    if (!dirty) return;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warn);
    return () => {
      onDirty(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty, onDirty]);

  function adopt(disk: EpisodeScript) {
    setBase(disk);
    setDraft(disk.production);
    setFields(disk.issues);
    setMarkdown(undefined);
    setFormat(undefined);
    setEffectCue(undefined);
    setConflict(undefined);
  }

  function edit(production: Production) {
    setDraft(production);
    setFields([]);
    setError(undefined);
    setStatus("");
  }

  async function readDisk() {
    setConflict({});
    try {
      setConflict({ disk: await api.getScript(project, episode) });
    } catch (error) {
      setConflict({ error: errorMessage(error) });
    }
    requestAnimationFrame(() => conflictHeading.current?.focus());
  }

  async function save() {
    if (!draft || !dirty || pending.current || conflict) return;
    pending.current = true;
    setBusy(true);
    setStatus("Saving…");
    setError(undefined);
    setFields([]);
    try {
      adopt(await api.saveScript(project, episode, base.revision, draft, markdown));
      setStatus("Script saved.");
    } catch (error) {
      setStatus("");
      if (error instanceof ApiError && error.code === "revision_conflict") await readDisk();
      else if (error instanceof ApiError && error.fields.length) setFields(error.fields);
      else setError(errorMessage(error));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function importDraft(format: ImportFormat, text: string, companion?: string) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      const result = await api.importScript(project, episode, format, text, companion);
      edit(result.production);
      setFields(result.issues);
      setMarkdown(format === "markdown" ? text : companion);
      setFormat(undefined);
      setStatus(`${format === "markdown" ? "Markdown" : "YAML"} loaded into draft.`);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function importAsset(cueId: string, file: File) {
    if (!draft || pending.current || conflict) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    setStatus("Importing audio…");
    try {
      const { id } = await api.uploadAudio(project, file);
      const stem = assetIdFromFilename(file.name);
      const asset = base.options.assets.includes(stem) ? `${stem}-${id.slice(0, 8)}` : stem;
      const updated = await api.registerAsset(project, episode, base.revision, asset, id);
      attachAsset(updated, draft, cueId, { asset });
      setStatus("Audio imported. Save the script to attach it.");
    } catch (error) {
      setStatus("");
      if (error instanceof ApiError && error.code === "revision_conflict") await readDisk();
      else setError(errorMessage(error));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function attachAsset(updated: EpisodeScript, production: Production, cueId: string, change: Partial<Cue>) {
    setBase(updated);
    edit({ ...production, scenes: production.scenes.map(scene => ({
      ...scene, events: scene.events.map(cue => cue.id === cueId ? { ...cue, ...change } : cue),
    })) });
  }

  async function generateEffect(request: EffectRequest, cap: number, description: string) {
    if (!draft || !activeEffectCue || pending.current || conflict) throw new Error("The script editor is busy.");
    pending.current = true;
    setBusy(true);
    try {
      const { script, take_id } = await api.generateEffect(project, episode, request, cap);
      if (request.name !== activeEffectCue.asset || !activeEffectCue.description?.trim()) {
        attachAsset(script, draft, activeEffectCue.id, { asset: request.name, description });
        setStatus("Effect ready. Save the script to keep the cue and its description.");
      } else {
        setBase(script);
        if (!dirty) setDraft(script.production);
        setStatus("Effect ready.");
      }
      refreshTakes();
      return take_id;
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function jumpToCue(id: string) {
    const row = document.getElementById(`cue-${id}`);
    row?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: "nearest" });
  }

  const rootFields = fields.filter(issue => issue.path[2] !== "scenes" || typeof issue.path[3] !== "number");
  const keys = sceneKeys(draft?.scenes ?? []);
  const canAudition = !!base.yaml && !dirty && !conflict && !base.issues.length;
  const activeAudioCue = draft?.scenes.flatMap(scene => scene.events).find(cue => cue.id === audioCue?.id);
  const activeEffectCue = draft?.scenes.flatMap(scene => scene.events).find(cue => cue.id === effectCue);

  return (
    <>
      <a className="script-back" href={`#project/${project}`}>← Back to project</a>
      <nav className="project-nav" aria-label="Episode pages">
        <a href={`#project/${project}/${episode}`} aria-current="page">Script</a>
        <a href={`#project/${project}/${episode}/video`}>Video</a>
      </nav>
      <header className="page-header project-header">
        <div><h1>{base.title}</h1><p>Script editor · {episode}</p></div>
        <p className="save-status" role="status">{status || (dirty ? "Unsaved changes" : "")}</p>
      </header>
      {conflict && (
        <section className="panel conflict-panel" aria-labelledby="script-conflict">
          <h2 id="script-conflict" ref={conflictHeading} tabIndex={-1}>Script changed on disk</h2>
          <p>Your draft is still open. Review the disk version before loading it.</p>
          {conflict.disk ? (
            <>
              {base.yaml === conflict.disk.yaml ? <p>The project settings or Markdown source changed.</p> : (
                <div className="script-comparison">
                  <div><h3>When opened</h3><DiskScript source={base.yaml} /></div>
                  <div><h3>On disk</h3><DiskScript source={conflict.disk.yaml} /></div>
                </div>
              )}
              <button type="button" className="button secondary" onClick={() => {
                if (!conflict.disk) return;
                adopt(conflict.disk);
                setStatus("Disk version loaded.");
              }}>Load disk version and discard draft</button>
            </>
          ) : conflict.error ? (
            <><ErrorMessage message={conflict.error} /><button type="button" className="button secondary" onClick={readDisk}>Try again</button></>
          ) : <p role="status">Reading the disk version…</p>}
        </section>
      )}
      {canAudition && activeAudioCue && (
        <AudioEditor key={`${base.revision}:${activeAudioCue.id}`} project={project} episode={episode}
          revision={base.revision} cue={activeAudioCue} seek={seek} refresh={takeRefresh}
          retake={base.mode !== "manual" && activeAudioCue.type === "dialogue" && !activeAudioCue.required_recording
            ? () => setReview({ cue: activeAudioCue.id }) : undefined}
          onHighlight={setPlayingCue} onJump={jumpToCue} onRanges={setWaveformCues}
          onClose={() => setAudioCue(undefined)} onChanged={refreshTakes} />
      )}
      {base.mode !== "manual" && <SynthesisEditor project={project} episode={episode} revision={base.revision}
        cues={draft?.scenes.flatMap(scene => scene.events) ?? []} target={review} dirty={!canAudition}
        onComplete={refreshTakes} onClose={() => setReview(undefined)} />}
      {activeEffectCue && base.mode !== "manual" && (
        <EffectEditor key={activeEffectCue.id} project={project} episode={episode} revision={base.revision}
          cue={activeEffectCue.id} asset={activeEffectCue.asset} description={activeEffectCue.description}
          effects={base.options.sound_effects} assetWavs={base.options.asset_wavs}
          disabled={busy || !!conflict} onGenerate={generateEffect} onClose={() => {
            setEffectCue(undefined);
            jumpToCue(activeEffectCue.id);
          }} onConflict={() => { void readDisk(); }} onReconcile={() => setReview({})} />
      )}
      <RenderPanel project={project} episode={episode} revision={base.revision} scenes={base.production?.scenes ?? []}
        canRender={canAudition && !busy} dirty={dirty} refresh={takeRefresh} onJump={jumpToCue} />
      <form noValidate onSubmit={event => { event.preventDefault(); void save(); }}>
        <fieldset className="script-content" disabled={busy || !!conflict}>
          <div className="panel script-controls">
            <div className="actions">
              <button type="submit" className="button primary" disabled={!draft || !dirty}>Save script</button>
              <button type="button" className="button secondary" aria-expanded={format === "markdown"}
                onClick={() => setFormat(format === "markdown" ? undefined : "markdown")}>Import Markdown</button>
              <button type="button" className="button secondary" aria-expanded={format === "yaml"}
                onClick={() => setFormat(format === "yaml" ? undefined : "yaml")}>Import YAML</button>
              {base.mode !== "manual" && <button type="button" className="button secondary" disabled={!canAudition}
                onClick={() => setReview({})}>Review generation</button>}
            </div>
            {format && <ImportPanel key={format} format={format} replacing={!!base.yaml || dirty}
              onCancel={() => setFormat(undefined)} onImport={(text, companion) => importDraft(format, text, companion)} />}
            <ErrorMessage message={error} />
            <IssueList issues={draft ? rootFields : fields} />
            {draft ? (
              <div className="script-metadata">
                <label className="field"><span>Script title</span>
                  <input value={draft.title} onChange={event => edit({ ...draft, title: event.target.value })} />
                </label>
                <label className="field"><span>Language code</span>
                  <input value={draft.language} onChange={event => edit({ ...draft, language: event.target.value })} />
                </label>
              </div>
            ) : (
              <details className="scene-directions"><summary>Show saved YAML</summary><DiskScript source={base.yaml} /></details>
            )}
          </div>
          {draft?.scenes.map((scene, index) => (
            <SceneEditor key={keys[index]} scene={scene} index={index} count={draft.scenes.length} options={base.options}
              audio={{
                active: playingCue, seekable: new Set(waveformCues), canAudition,
                open: cue => { setSeek(undefined); setAudioCue(cue); },
                seek: id => {
                  setSeek({ id });
                  document.querySelector(".audition-waveform")?.scrollIntoView({ block: "nearest" });
                },
                importAsset,
                generateEffect: base.mode === "manual" ? undefined : setEffectCue,
              }}
              earlier={draft.scenes.slice(0, index).flatMap(scene => scene.events.map(cue => cue.id))} issues={fields}
              onEdit={updated => edit({ ...draft, scenes: draft.scenes.map((item, i) => i === index ? updated : item) })}
              onRemove={() => edit({ ...draft, scenes: draft.scenes.filter((_, i) => i !== index) })}
              onMove={offset => edit({ ...draft, scenes: moved(draft.scenes, index, offset) })} />
          ))}
          {draft && <button className="button secondary add-scene" type="button" onClick={() => {
            const id = `scene-${crypto.randomUUID().slice(0, 8)}`;
            edit({ ...draft, scenes: [...draft.scenes, { id, environment: base.options.environments[0] ?? "", events: [] }] });
          }}>Add scene</button>}
        </fieldset>
      </form>
    </>
  );
}

export function OpenScript({ project, episode, onDirty }: {
  project: string;
  episode: string;
  onDirty: (dirty: boolean) => void;
}) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<EpisodeScript | string>();
  useEffect(() => {
    const controller = new AbortController();
    api.getScript(project, episode, controller.signal).then(result => {
      if (!controller.signal.aborted) setResult(result);
    }).catch(error => {
      if (!controller.signal.aborted) setResult(errorMessage(error));
    });
    return () => controller.abort();
  }, [project, episode, attempt]);

  if (typeof result === "string") {
    return (
      <>
        <a className="script-back" href={`#project/${project}`}>← Back to project</a>
        <header className="page-header"><h1>Script editor</h1></header>
        <ErrorMessage message={result} />
        <button className="button secondary" onClick={() => { setResult(undefined); setAttempt(value => value + 1); }}>
          Try again
        </button>
      </>
    );
  }
  if (!result) return <p role="status">Opening script…</p>;
  return <ScriptEditor initial={result} project={project} episode={episode} onDirty={onDirty} />;
}
