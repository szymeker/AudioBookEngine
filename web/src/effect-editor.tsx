import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type { EffectQuote, EffectRequest, SoundEffect } from "./api";
import { assetWavLabel, ErrorMessage, errorMessage, identifierPattern } from "./components";

export function EffectEditor({ project, episode, revision, cue, asset, description, effects, assetWavs, disabled, onGenerate, onClose,
  onConflict, onReconcile }: {
  project: string;
  episode: string;
  revision: string;
  cue: string;
  asset?: string;
  description?: string | null;
  effects: string[];
  assetWavs: Record<string, boolean>;
  disabled: boolean;
  onGenerate: (request: EffectRequest, cap: number, description: string) => Promise<number>;
  onClose: () => void;
  onConflict: () => void;
  onReconcile: () => void;
}) {
  const [existing, setExisting] = useState(asset && effects.includes(asset) ? asset : "");
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState(description ?? "");
  const [duration, setDuration] = useState("1500");
  const [model, setModel] = useState<SoundEffect["model_id"]>("eleven_text_to_sound_v2");
  const [loop, setLoop] = useState(false);
  const [cap, setCap] = useState("");
  const [review, setReview] = useState<{ request: EffectRequest; quote: EffectQuote }>();
  const [result, setResult] = useState<{ id: number; name: string }>();
  const [error, setError] = useState<string>();
  const [activity, setActivity] = useState<"estimate" | "generate">();
  const pending = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const quote = review?.request.revision === revision ? review.quote : undefined;
  const capValue = quote?.take_id ? 0 : Number(cap);
  const busy = !!activity || disabled;
  const issue = error || quote?.issue;

  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "nearest" });
  }, []);

  function reset() {
    setReview(undefined);
    setResult(undefined);
    setError(undefined);
  }

  function showError(error: unknown) {
    if (error instanceof ApiError && error.code === "revision_conflict") onConflict();
    setError(errorMessage(error));
  }

  async function estimate() {
    if (busy || pending.current || (!existing && !prompt.trim())) return;
    pending.current = true;
    setActivity("estimate");
    reset();
    const request = {
      revision, name: existing || name,
      sound_effect: existing ? undefined : { text: prompt.trim(), duration_ms: Number(duration), model_id: model, loop },
    };
    try {
      const quote = await api.estimateEffect(project, episode, request);
      setReview({ request, quote });
      setCap(quote.credits?.toString() ?? "");
    } catch (error) {
      showError(error);
    } finally {
      pending.current = false;
      setActivity(undefined);
    }
  }

  const canGenerate = quote && !quote.issue && quote.credits !== null && Number.isSafeInteger(capValue)
    && capValue >= quote.credits;

  async function generate() {
    if (busy || pending.current || !review || !quote || !canGenerate) return;
    pending.current = true;
    setActivity("generate");
    setError(undefined);
    try {
      const id = await onGenerate(review.request, capValue, quote.sound_effect.text);
      setResult({ id, name: review.request.name });
    } catch (error) {
      showError(error);
    } finally {
      pending.current = false;
      setActivity(undefined);
      setReview(undefined);
    }
  }

  return (
    <section className="panel audio-panel" aria-label="Sound effect generation">
      <header className="collection-heading">
        <h2 tabIndex={-1} ref={heading}>Generate effect · {cue}</h2>
        <button type="button" className="button quiet" disabled={!!activity} onClick={onClose}>Close effect generation</button>
      </header>
      <form className="form-stack" onSubmit={event => { event.preventDefault(); void estimate(); }}>
        <fieldset className="audio-tools" disabled={busy} onChange={reset}>
          {!!effects.length && <label className="field audio-file"><span>Effect source</span>
            <select value={existing} onChange={event => setExisting(event.target.value)}>
              <option value="">New effect</option>
              {effects.map(effect => <option key={effect} value={effect}>
                {assetWavLabel(effect, assetWavs[effect])}
              </option>)}
            </select>
          </label>}
          {!existing && <>
            <label className="field audio-file"><span>Asset ID</span>
              <input required pattern={identifierPattern} value={name} onChange={event => setName(event.target.value)} />
            </label>
            <label className="field"><span>Sound prompt</span>
              <textarea required rows={3} value={prompt} onChange={event => setPrompt(event.target.value)} />
            </label>
            <div className="actions">
              <label className="field"><span>Duration (ms)</span>
                <input type="number" required min={500} max={30000} step={1} value={duration}
                  onChange={event => setDuration(event.target.value)} />
              </label>
              <label className="field"><span>Model</span>
                <select value={model} onChange={event => setModel(event.target.value as SoundEffect["model_id"])}>
                  <option value="eleven_text_to_sound_v2">ElevenLabs Sound Effects v2</option>
                  <option value="eleven_text_to_sound_v3">ElevenLabs Sound Effects v3</option>
                </select>
              </label>
              <label className="check-field"><input type="checkbox" checked={loop}
                onChange={event => setLoop(event.target.checked)} /> Generate a seamless loop</label>
            </div>
          </>}
          <div className="actions">
            <button type="submit" className="button secondary" disabled={!existing && (!name || !prompt.trim())}>
              Estimate effect
            </button>
          </div>
        </fieldset>
        {quote && <fieldset className="audio-tools" disabled={busy}>
          {existing && <p>{quote.sound_effect.text} · {quote.sound_effect.duration_ms} ms</p>}
          <dl className="credit-summary">
            <div><dt>Estimated credits</dt><dd>{quote.credits ?? "Unknown"}</dd></div>
            <div><dt>Episode credits remaining</dt><dd>{quote.remaining ?? "No cap set"}</dd></div>
          </dl>
          {!quote.issue && <div className="actions">
            {!quote.take_id && <label className="field"><span>Authorize up to (credits)</span>
              <input type="number" min={quote.credits ?? 1} step={1} value={cap}
                onChange={event => setCap(event.target.value)} />
            </label>}
            <button type="button" className="button primary" disabled={!canGenerate} onClick={generate}>
              {quote.take_id ? "Use cached effect" : "Generate effect"}
            </button>
          </div>}
        </fieldset>}
      </form>
      {activity && <p role="status">{activity === "estimate" ? "Estimating effect…" : "Preparing effect audio…"}</p>}
      <ErrorMessage message={issue ?? undefined} />
      {issue?.includes("Reconcile") && <button type="button" className="button secondary" onClick={onReconcile}>
        Review outstanding requests
      </button>}
      {result && <div className="audio-tools">
        <p role="status">Effect {result.name} ready.</p>
        <audio controls preload="none" aria-label={`Play ${result.name}`} src={api.takeUrl(project, result.id)} />
      </div>}
    </section>
  );
}
