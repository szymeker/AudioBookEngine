import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Audition, Cue, CueRange, CueTakes, Take } from "./api";
import { ErrorMessage, errorMessage } from "./components";

type Seek = { id: string };

function formatTime(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${(seconds % 60).toFixed(2).padStart(5, "0")}`;
}

function atTime(ranges: CueRange[], time: number) {
  const overlaps = ranges.filter(range => range.start <= time && time < range.end);
  return overlaps.find(range => range.type === "dialogue" || range.type === "recording") ?? overlaps.at(-1);
}

function Waveform({ mix, take, initialCue, request, onHighlight, onJump, audioRef }: {
  mix: Audition;
  take?: number;
  initialCue: string;
  request?: Seek;
  onHighlight: (id?: string) => void;
  onJump: (id: string) => void;
  audioRef: React.RefObject<HTMLAudioElement | null>;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const markerFocus = useRef<HTMLInputElement>(null);
  const seekTarget = useRef<number | undefined>(undefined);
  const [url, setUrl] = useState("");
  const [time, setTime] = useState(0);

  useEffect(() => {
    const source = URL.createObjectURL(mix.audio);
    setUrl(source);
    return () => URL.revokeObjectURL(source);
  }, [mix]);

  function seek(time: number, cue?: string, jump = false) {
    if (!audioRef.current) return;
    seekTarget.current = time;
    audioRef.current.currentTime = time;
    setTime(time);
    const id = cue ?? atTime(mix.ranges, time)?.id;
    onHighlight(id);
    if (jump && id) onJump(id);
  }

  useEffect(() => {
    if (!request) return;
    const range = mix.ranges.find(range => range.id === request.id);
    if (range) {
      seek(range.start, range.id);
      markerFocus.current?.focus();
    }
  }, [request]);

  useEffect(() => {
    const drawing = canvas.current?.getContext("2d");
    if (!drawing) return;
    const { width, height } = drawing.canvas;
    drawing.clearRect(0, 0, width, height);
    const step = width / mix.peaks.length;
    mix.peaks.forEach((peak, i) => {
      const bar = Math.max(2, peak * (height - 12));
      drawing.fillStyle = i * step <= width * time / mix.duration ? "#a7e9d8" : "#557a79";
      drawing.fillRect(i * step, (height - bar) / 2, Math.max(1, step), bar);
    });
    drawing.fillStyle = "#f4cd83";
    drawing.fillRect(Math.min(width - 2, width * time / mix.duration), 0, 2, height);
  }, [mix, time]);

  const current = atTime(mix.ranges, time);
  return (
    <div className="audition-waveform">
      <div className="collection-heading">
        <h3>Scene waveform{take !== undefined ? ` · Take ${take}` : ""}</h3>
        <span className="waveform-time">{formatTime(time)} / {formatTime(mix.duration)}</span>
      </div>
      <canvas ref={canvas} width={900} height={96} aria-hidden="true" onClick={event => {
        const area = event.currentTarget.getBoundingClientRect();
        seek(Math.max(0, Math.min(1, (event.clientX - area.left) / area.width)) * mix.duration, undefined, true);
      }} />
      <input ref={markerFocus} aria-label="Seek scene waveform" type="range" min={0} max={mix.duration} step="any"
        value={time} onChange={event => seek(event.target.valueAsNumber, undefined, true)} />
      <audio ref={audioRef} src={url || undefined} aria-label="Scene audition" controls preload="auto"
        onLoadedMetadata={() => {
          const start = mix.ranges.find(range => range.id === initialCue);
          if (start) seek(start.start, start.id);
        }}
        onTimeUpdate={event => {
          const time = event.currentTarget.currentTime;
          setTime(time);
          if (!event.currentTarget.paused) onHighlight(atTime(mix.ranges, time)?.id);
        }}
        onSeeked={event => {
          const time = event.currentTarget.currentTime;
          setTime(time);
          if (time !== seekTarget.current) onHighlight(atTime(mix.ranges, time)?.id);
          seekTarget.current = undefined;
        }} />
      <div className="waveform-cues" aria-label="Waveform cues">
        {mix.ranges.map(range => <button key={range.id} type="button" className="button quiet compact"
          aria-current={current?.id === range.id ? "true" : undefined}
          onClick={() => seek(range.start, range.id, true)}>{range.id} <small>{formatTime(range.start)}</small></button>)}
      </div>
      {!!mix.issues.length && <details className="scene-directions"><summary>Audio missing from this audition</summary>
        <ul>{mix.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>
      </details>}
    </div>
  );
}

function takeLabel(take: Take) {
  return `Take ${take.id} · ${take.label ?? (take.origin === "synthesis" ? "Synthesized" : "Recording")}`;
}

export function AudioEditor({
  project, episode, revision, cue, seek, refresh, retake, onHighlight, onJump, onRanges, onClose, onChanged,
}: {
  project: string;
  episode: string;
  revision: string;
  cue: Cue;
  seek?: Seek;
  refresh: number;
  retake?: () => void;
  onHighlight: (id?: string) => void;
  onJump: (id: string) => void;
  onRanges: (ids: string[]) => void;
  onClose: () => void;
  onChanged: () => void;
}) {
  const performance = cue.type === "dialogue" || cue.type === "recording";
  const [takes, setTakes] = useState<CueTakes>();
  const [mix, setMix] = useState<{ audio: Audition; take?: number; number: number }>();
  const [alone, setAlone] = useState<number>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const pending = useRef(false);
  const mounted = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const contextPlayer = useRef<HTMLAudioElement>(null);
  const soloPlayer = useRef<HTMLAudioElement>(null);

  useEffect(() => {
    mounted.current = true;
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "nearest" });
    return () => { mounted.current = false; onRanges([]); onHighlight(); };
  }, []);

  useEffect(() => {
    if (!performance) return;
    const controller = new AbortController();
    api.cueTakes(project, episode, cue.id, revision, controller.signal).then(result => {
      if (!controller.signal.aborted) setTakes(result);
    }).catch(error => {
      if (!controller.signal.aborted) setError(errorMessage(error));
    });
    return () => controller.abort();
  }, [project, episode, revision, cue.id, performance, refresh]);

  async function run(action: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    try {
      await action();
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function change(payload: object) {
    return run(async () => {
      setTakes(await api.changeTake(project, episode, cue.id, revision, payload));
      onChanged();
    });
  }

  function context(take?: number) {
    soloPlayer.current?.pause();
    contextPlayer.current?.pause();
    return run(async () => {
      const audio = await api.audition(project, episode, revision, cue.id, take);
      if (!mounted.current) return;
      setMix(mix => ({ audio, take, number: (mix?.number ?? 0) + 1 }));
      onRanges(audio.ranges.map(range => range.id));
    });
  }

  return (
    <section className="panel audio-panel" aria-label="Audio audition">
      <header className="collection-heading">
        <h2 ref={heading} tabIndex={-1}>{performance ? "Takes" : "Scene audition"} · {cue.id}</h2>
        <button type="button" className="button quiet" disabled={busy} onClick={onClose}>Close audio</button>
      </header>
      <ErrorMessage message={error} />
      <fieldset className="audio-tools" disabled={busy}>
        {performance && <>
          <div className="actions">
            <label className="field audio-file">
              <span>Import voice WAV</span>
              <input type="file" accept=".wav,audio/wav" onChange={event => {
                const file = event.target.files?.[0];
                if (file) void run(async () => {
                  const media = await api.uploadAudio(project, file);
                  setTakes(await api.changeTake(project, episode, cue.id, revision, {
                    action: "import", media_id: media.id, label: file.name.slice(0, 200),
                  }));
                  onChanged();
                });
                event.target.value = "";
              }} />
            </label>
            {retake && <button type="button" className="button secondary" onClick={retake}>Review retake</button>}
            <button type="button" className="button secondary" onClick={() => context()}>Load scene waveform</button>
            {takes?.locked ? <button type="button" className="button secondary" onClick={() => change({ action: "unlock" })}>
              Unlock take
            </button> : takes?.active_id && <button type="button" className="button secondary"
              onClick={() => change({ action: "lock" })}>Lock current take</button>}
          </div>
          {takes?.issue && <p className="audio-note">{takes.issue}</p>}
          {!!takes?.candidates.length && <ul className="take-list">
            {takes.candidates.map(take => (
              <li key={take.id} className="take-row">
                <div><strong>{takeLabel(take)}</strong>
                  {takes.active_id === take.id && <small>{takes.locked ? "Selected and locked" : "Current take"}</small>}
                  {!take.compatible && <small>Earlier script or voice settings</small>}
                </div>
                <div className="actions">
                  <button type="button" className="button quiet compact" onClick={() => {
                    contextPlayer.current?.pause();
                    if (alone === take.id) {
                      void soloPlayer.current?.play().catch(() => undefined);
                    } else setAlone(take.id);
                  }}>Play alone</button>
                  <button type="button" className="button secondary compact" disabled={!take.compatible}
                    onClick={() => context(take.id)}>In context</button>
                  <button type="button" className="button secondary compact"
                    disabled={!take.compatible || takes.locked || takes.active_id === take.id}
                    onClick={() => change({ action: "select", take_id: take.id })}>Select take</button>
                </div>
              </li>
            ))}
          </ul>}
        </>}
        {!performance && <button type="button" className="button secondary" onClick={() => context()}>Load scene waveform</button>}
      </fieldset>
      {alone !== undefined && <audio ref={soloPlayer} key={alone} src={api.takeUrl(project, alone)} controls autoPlay
        aria-label={`Take ${alone} audition`} onPlay={() => contextPlayer.current?.pause()} />}
      {busy && <p role="status">Working with audio…</p>}
      {mix && <div onPlayCapture={() => soloPlayer.current?.pause()}>
        <Waveform key={mix.number} mix={mix.audio} take={mix.take} initialCue={cue.id} request={seek}
          onHighlight={onHighlight} onJump={onJump} audioRef={contextPlayer} />
      </div>}
    </section>
  );
}
