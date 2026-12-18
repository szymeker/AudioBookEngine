import { useId, useState } from "react";
import type { Cue, CueType, FieldIssue, Scene, ScriptOptions } from "./api";

export const cueLabels: Record<CueType, string> = {
  dialogue: "Dialogue",
  recording: "Recording",
  pause: "Pause",
  environment: "Room change",
  sfx: "Sound effect",
  ambience: "Ambience",
  music: "Music",
};

export function sceneKeys(items: { id: string }[]) {
  const counts = new Map<string, number>();
  return items.map(({ id }) => {
    const count = counts.get(id) ?? 0;
    counts.set(id, count + 1);
    return `${id}:${count}`;
  });
}

export function newCue(type: CueType, options: ScriptOptions): Cue {
  const cue = { id: `e${crypto.randomUUID().replaceAll("-", "")}`, type };
  const character = Object.keys(options.speakers)[0] ?? "";
  switch (type) {
    case "dialogue":
      return { ...cue, character, emotion: options.emotions[0] ?? "", text: "" };
    case "recording":
      return { ...cue, character, transcript: "" };
    case "pause":
      return { ...cue, duration_ms: 500 };
    case "environment":
      return { ...cue, environment: options.environments[0] ?? "" };
    default:
      return { ...cue, asset: options.assets[0] ?? "", mode: type === "sfx" ? "sequential" : "overlay" };
  }
}

export function moved<T>(items: T[], index: number, offset: number) {
  const result = [...items];
  const target = index + offset;
  if (result[index] !== undefined && result[target] !== undefined) {
    [result[index], result[target]] = [result[target], result[index]];
  }
  return result;
}

export function IssueList({ issues, id }: { issues: FieldIssue[]; id?: string }) {
  if (!issues.length) return null;
  return (
    <ul className="notice notice-error script-issues" id={id} role="alert">
      {issues.map((issue, index) => (
        <li key={index}>{issue.line ? `Line ${issue.line} · ` : ""}{issue.message}</li>
      ))}
    </ul>
  );
}

function Choice({ label, value, options, onChange, empty = "Choose…", labels }: {
  label: string;
  value: string;
  options: string[];
  onChange: (value: string) => void;
  empty?: string;
  labels?: Record<string, string>;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <select value={value} onChange={event => onChange(event.target.value)}>
        <option value="">{empty}</option>
        {value && !options.includes(value) && <option value={value}>{value} (unavailable)</option>}
        {options.map(option => <option value={option} key={option}>{labels?.[option] ?? option}</option>)}
      </select>
    </label>
  );
}

function MoveButtons({ name, index, length, onMove, onRemove }: {
  name: string;
  index: number;
  length: number;
  onMove: (offset: number) => void;
  onRemove: () => void;
}) {
  return (
    <div className="item-actions">
      <button type="button" className="button step-button" aria-label={`Move ${name} up`}
        disabled={index === 0} onClick={() => onMove(-1)}>↑</button>
      <button type="button" className="button step-button" aria-label={`Move ${name} down`}
        disabled={index === length - 1} onClick={() => onMove(1)}>↓</button>
      <button type="button" className="button quiet compact" aria-label={`Remove ${name}`}
        onClick={onRemove}>Remove</button>
    </div>
  );
}

function CueRow({ cue, index, count, options, earlier, issues, onEdit, onMove, onRemove }: {
  cue: Cue;
  index: number;
  count: number;
  options: ScriptOptions;
  earlier: string[];
  issues: FieldIssue[];
  onEdit: (change: Partial<Cue>) => void;
  onMove: (offset: number) => void;
  onRemove: () => void;
}) {
  const issueId = useId();
  const performance = cue.type === "dialogue" || cue.type === "recording";
  const media = cue.type === "sfx" || cue.type === "ambience" || cue.type === "music";
  const mode = cue.mode ?? (cue.type === "sfx" ? "sequential" : "overlay");

  return (
    <li className="cue" aria-label={`Cue ${index + 1} · ${cueLabels[cue.type]}`}
      aria-describedby={issues.length ? issueId : undefined}>
      <div className="cue-heading">
        <div><strong>{cueLabels[cue.type]}</strong><code>{cue.id}</code>
          {cue.origin && <small>Markdown line {cue.origin.line}</small>}
        </div>
        <MoveButtons name={`cue ${index + 1}`} index={index} length={count} onMove={onMove} onRemove={onRemove} />
      </div>
      <IssueList issues={issues} id={issueId} />
      <div className="cue-fields">
        {performance && <Choice label="Speaker" value={cue.character ?? ""} options={Object.keys(options.speakers)}
          labels={options.speakers} onChange={character => onEdit({ character })} />}
        {cue.type === "dialogue" && <Choice label="Emotion" value={cue.emotion ?? ""} options={options.emotions}
          onChange={emotion => onEdit({ emotion })} />}
        {performance && (
          <label className="field cue-text">
            <span>{cue.type === "dialogue" ? "Dialogue text" : "Transcript"}</span>
            <textarea rows={2} value={cue.type === "dialogue" ? cue.text : cue.transcript}
              onChange={event => onEdit(cue.type === "dialogue"
                ? { text: event.target.value } : { transcript: event.target.value })} />
          </label>
        )}
        {cue.type === "pause" && (
          <label className="field">
            <span>Pause (ms)</span>
            <input type="number" min={1} step={1} value={cue.duration_ms ?? ""}
              onChange={event => onEdit({ duration_ms: event.target.value === "" ? null : event.target.valueAsNumber })} />
          </label>
        )}
        {cue.type === "environment" && <Choice label="Room" value={cue.environment ?? ""} options={options.environments}
          onChange={environment => onEdit({ environment })} />}
        {media && <>
          <Choice label="Asset" value={cue.asset ?? ""} options={options.assets} onChange={asset => onEdit({ asset })} />
          <label className="field">
            <span>Playback</span>
            <select value={mode} onChange={event => {
              const mode = event.target.value === "sequential" ? "sequential" : "overlay";
              onEdit(mode === "sequential" && cue.anchor ? { mode, anchor: null } : { mode });
            }}>
              <option value="sequential">Sequential</option>
              <option value="overlay">Overlay</option>
            </select>
          </label>
        </>}
        {(cue.anchor || (media && mode === "overlay")) && (
          <Choice label="Anchor to cue" empty="None" value={cue.anchor?.event ?? ""} options={earlier}
            onChange={event => onEdit({ anchor: event ? { ...cue.anchor, event } : null })} />
        )}
      </div>
    </li>
  );
}

export function SceneEditor({ scene, index, count, options, earlier, issues, onEdit, onMove, onRemove }: {
  scene: Scene;
  index: number;
  count: number;
  options: ScriptOptions;
  earlier: string[];
  issues: FieldIssue[];
  onEdit: (scene: Scene) => void;
  onMove: (offset: number) => void;
  onRemove: () => void;
}) {
  const heading = useId();
  const [type, setType] = useState<CueType>("dialogue");
  const [pasting, setPasting] = useState(false);
  const [paste, setPaste] = useState("");
  const here = issues.filter(issue => issue.path[2] === "scenes" && issue.path[3] === index);
  const sceneIssues = here.filter(issue => issue.path[4] !== "events" || typeof issue.path[5] !== "number");
  const keys = sceneKeys(scene.events);

  function insert(cues: Cue[]) {
    onEdit({ ...scene, events: [...scene.events, ...cues] });
  }

  return (
    <section className="panel script-scene" aria-labelledby={heading}>
      <header className="collection-heading">
        <div className="scene-title"><h2 id={heading}>Scene {index + 1}</h2><code>{scene.id}</code></div>
        <MoveButtons name={`scene ${index + 1}`} index={index} length={count} onMove={onMove} onRemove={onRemove} />
      </header>
      <Choice label="Scene room" value={scene.environment} options={options.environments}
        onChange={environment => onEdit({ ...scene, environment })} />
      <IssueList issues={sceneIssues} />
      {!!scene.directions?.length && (
        <details className="scene-directions"><summary>Stage directions</summary>
          <ul>{scene.directions.map((direction, number) => (
            <li key={number}>Line {direction.line} · {direction.text}</li>
          ))}</ul>
        </details>
      )}
      <ol className="cue-list">
        {scene.events.map((cue, cueIndex) => (
          <CueRow key={keys[cueIndex]} cue={cue} index={cueIndex} count={scene.events.length}
            earlier={[...earlier, ...scene.events.slice(0, cueIndex).map(cue => cue.id)]}
            options={options} issues={here.filter(issue => issue.path[4] === "events" && issue.path[5] === cueIndex)}
            onEdit={change => onEdit({
              ...scene, events: scene.events.map((event, position) => position === cueIndex ? { ...event, ...change } : event),
            })}
            onMove={offset => onEdit({ ...scene, events: moved(scene.events, cueIndex, offset) })}
            onRemove={() => onEdit({ ...scene, events: scene.events.filter((_, position) => position !== cueIndex) })} />
        ))}
      </ol>
      <div className="actions cue-tools">
        <label className="field">
          <span>Cue type</span>
          <select value={type} onChange={event => setType(event.target.value as CueType)}>
            {Object.entries(cueLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </label>
        <button type="button" className="button secondary" onClick={() => insert([newCue(type, options)])}>Add cue</button>
        <button type="button" className="button quiet" aria-expanded={pasting} onClick={() => setPasting(!pasting)}>Paste text</button>
      </div>
      {pasting && (
        <div className="inline-form form-stack">
          <label className="field">
            <span>Text to paste</span>
            <small>Each nonblank line becomes a dialogue cue.</small>
            <textarea value={paste} rows={4} onChange={event => setPaste(event.target.value)} />
          </label>
          <div className="actions">
            <button type="button" className="button secondary" disabled={!paste.trim()} onClick={() => {
              insert(paste.split(/\r\n?|\n/).map(line => line.trim()).filter(Boolean)
                .map(text => ({ ...newCue("dialogue", options), text })));
              setPaste("");
              setPasting(false);
            }}>Add pasted lines</button>
          </div>
        </div>
      )}
    </section>
  );
}
