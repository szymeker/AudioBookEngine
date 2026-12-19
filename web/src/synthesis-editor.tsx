import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import type { Cue, OutstandingSynthesis, Quote, SynthesisJob } from "./api";
import { ErrorMessage, errorMessage } from "./components";

export type ReviewTarget = { cue?: string };

function ReconcileRequest({ row, onSettle }: {
  row: OutstandingSynthesis;
  onSettle: (row: OutstandingSynthesis, credits: number) => void;
}) {
  const [credits, setCredits] = useState(row.reported_credits?.toString() ?? "");
  const amount = Number(credits);
  const valid = credits.trim() !== "" && Number.isSafeInteger(amount) && amount >= 0 && amount < 10 ** 15;
  return (
    <form className="audio-tools reconciliation-request" onSubmit={event => {
      event.preventDefault();
      if (valid) onSettle(row, amount);
    }}>
      <h4>{row.episode} · {row.line_id} · Request {row.id}</h4>
      <p className="audio-note">
        Submitted {row.submitted_at} UTC{row.provider_request_id && <> · Provider request ID <code>{row.provider_request_id}</code></>}
        {row.take_id !== null && <> · Saved take {row.take_id}</>}
      </p>
      <dl className="credit-summary">
        <div><dt>Estimated credits</dt><dd>{row.estimated_credits}</dd></div>
        <div><dt>Reported credits</dt><dd>{row.reported_credits ?? "Unknown"}</dd></div>
      </dl>
      <div className="actions">
        <label className="field"><span>Actual credits</span>
          <input type="number" required min={0} max={10 ** 15 - 1} step={1} value={credits}
            onChange={event => setCredits(event.target.value)} />
        </label>
        <button type="submit" className="button primary" disabled={!valid}>Confirm credits</button>
      </div>
    </form>
  );
}

export function SynthesisEditor({ project, episode, revision, target, cues, dirty, onComplete, onClose }: {
  project: string;
  episode: string;
  revision: string;
  target?: ReviewTarget;
  cues: Cue[];
  dirty: boolean;
  onComplete: () => void;
  onClose: () => void;
}) {
  const storageKey = `synthesis:${project}:${episode}`;
  const [jobId, setJobId] = useState(() => sessionStorage.getItem(storageKey) ?? undefined);
  const [job, setJob] = useState<SynthesisJob>();
  const [variants, setVariants] = useState("1");
  const [cap, setCap] = useState("");
  const [review, setReview] = useState<{ quote: Quote; revision: string; target: ReviewTarget }>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [requests, setRequests] = useState<OutstandingSynthesis[]>([]);
  const [requestsError, setRequestsError] = useState<string>();
  const [requestsRefresh, refreshRequests] = useState(0);
  const [settlement, setSettlement] = useState<string>();
  const pending = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const quote = review?.target === target && review?.revision === revision ? review.quote : undefined;
  const running = !!jobId;
  const capValue = Number(cap);
  const variantCount = Number(variants);
  const visible = !!(target || job || running || error || settlement);

  useEffect(() => {
    if (!visible || running) return;
    const controller = new AbortController();
    api.outstandingSynthesis(project, controller.signal).then(rows => {
      if (!controller.signal.aborted) {
        setRequests(rows);
        setRequestsError(undefined);
      }
    }).catch(error => {
      if (!controller.signal.aborted) setRequestsError(errorMessage(error));
    });
    return () => controller.abort();
  }, [project, visible, running, requestsRefresh, target]);

  useEffect(() => {
    if (target) {
      setVariants("1");
      setError(undefined);
      heading.current?.focus({ preventScroll: true });
      heading.current?.scrollIntoView({ block: "nearest" });
    }
  }, [target]);

  useEffect(() => {
    if (!jobId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    function forget() {
      sessionStorage.removeItem(storageKey);
      setJobId(undefined);
    }
    async function poll() {
      try {
        const job = await api.synthesisStatus(project, episode, jobId!, controller.signal);
        if (controller.signal.aborted) return;
        setJob(job);
        if (job.status !== "review") setError(undefined);
        if (job.status === "running" || job.status === "cancelling") {
          timer = setTimeout(poll, 750);
        } else {
          forget();
          if (job.status !== "review") {
            setReview(undefined);
            onComplete();
          }
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        setError(errorMessage(error));
        if (error instanceof ApiError && error.code === "synthesis_not_found") forget();
        else timer = setTimeout(poll, 1500);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [project, episode, jobId, storageKey, onComplete]);

  async function updateEstimate() {
    setReview(undefined);
    if (!target || dirty) return;
    const quote = await api.reviewSynthesis(project, episode, revision, target.cue, variantCount);
    setCap(quote.remaining?.toString() ?? "");
    setReview({ quote, target, revision });
  }

  async function getEstimate() {
    if (!target || dirty || pending.current || running) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    setJob(undefined);
    try {
      await updateEstimate();
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      refreshRequests(count => count + 1);
      pending.current = false;
      setBusy(false);
    }
  }

  async function settle(row: OutstandingSynthesis, credits: number) {
    if (pending.current || running) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    setSettlement(undefined);
    try {
      const result = await api.settleSynthesis(project, row, credits);
      setRequests(rows => rows.filter(item => item.id !== row.id));
      setJob(undefined);
      setSettlement(`Request ${row.id} settled at ${result.confirmed_credits} credits.`);
      onComplete();
      if (requests.length === 1) await updateEstimate();
      else setReview(undefined);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      refreshRequests(count => count + 1);
      pending.current = false;
      setBusy(false);
    }
  }

  async function confirm() {
    if (!quote || requests.length || dirty || pending.current || running) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    // Keep the review ID even if the response is lost after the server accepts it.
    sessionStorage.setItem(storageKey, quote.id);
    try {
      setJob(await api.startSynthesis(project, episode, quote.id, capValue));
      setJobId(quote.id);
    } catch (error) {
      setError(errorMessage(error));
      if (error instanceof ApiError && error.code !== "connection") {
        sessionStorage.removeItem(storageKey);
        refreshRequests(count => count + 1);
      } else setJobId(quote.id);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function cancel() {
    if (!jobId || pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      setJob(await api.cancelSynthesis(project, episode, jobId));
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  if (!visible) return null;
  const name = target?.cue ? "Retake" : "Generate";
  return (
    <section className="panel audio-panel" aria-label="Speech synthesis">
      <header className="collection-heading">
        <h2 tabIndex={-1} ref={heading}>{target?.cue ? `Retake · ${target.cue}` : "Speech synthesis"}</h2>
        {running ? <button type="button" className="button quiet" disabled={busy || job?.status === "cancelling"}
          onClick={cancel}>Cancel synthesis</button> : <button type="button" className="button quiet" disabled={busy} onClick={() => {
          setJob(undefined);
          setReview(undefined);
          setError(undefined);
          setSettlement(undefined);
          setRequests([]);
          setRequestsError(undefined);
          onClose();
        }}>Close synthesis</button>}
      </header>
      <ErrorMessage message={error || (job?.status === "failed" ? job.message ?? undefined : undefined)} />
      {(running || busy || job?.status === "completed" || job?.status === "cancelled") && <p role="status">
        {running ? job?.status === "cancelling" ? "Cancelling synthesis…" : "Synthesis running…"
          : busy ? "Checking synthesis…" : job?.message}
      </p>}
      {settlement && <p role="status">{settlement}</p>}
      {!running && requestsError && <div className="audio-tools">
        <ErrorMessage message={requestsError} />
        <div className="actions">
          <button type="button" className="button secondary" disabled={busy}
            onClick={() => refreshRequests(count => count + 1)}>Reload outstanding requests</button>
        </div>
      </div>}
      {!running && requests.length > 0 && <section className="audio-tools" aria-labelledby="outstanding-synthesis">
        <h3 id="outstanding-synthesis">Reconcile outstanding synthesis</h3>
        <p>Verify the actual credits in ElevenLabs history before confirming each request.</p>
        <fieldset className="audio-tools" disabled={busy} aria-labelledby="outstanding-synthesis">
          {requests.map(row => <ReconcileRequest key={row.id} row={row} onSettle={settle} />)}
        </fieldset>
      </section>}
      {target && !running && <fieldset className="audio-tools" disabled={busy || dirty}>
        {dirty && <p>Save the script to review synthesis.</p>}
        <div className="actions">
          {target.cue && <label className="field"><span>Retake variants</span>
            <input type="number" min={1} step={1} value={variants} onChange={event => {
              setVariants(event.target.value);
              setReview(undefined);
            }} />
          </label>}
          <button type="button" className="button secondary" onClick={getEstimate}
            disabled={!Number.isSafeInteger(variantCount) || variantCount < 1}>Estimate {target.cue ? "retake" : "generation"}</button>
        </div>
        {quote && <>
          <dl className="credit-summary">
            <div><dt>Estimated credits</dt><dd>{quote.credits ?? "Rate required"}</dd></div>
            <div><dt>Episode credits remaining</dt><dd>{quote.remaining ?? "Budget required"}</dd></div>
            {quote.price !== null && <div><dt>Estimated cost</dt><dd>{quote.price} {quote.currency}</dd></div>}
          </dl>
          {quote.lines.length ? <ul className="review-lines">
            {quote.lines.map(line => {
              const text = cues.find(cue => cue.id === line.id)?.text;
              return <li key={line.id}>
                <code>{line.id}</code> · {line.variants} {line.variants === 1 ? "take" : "takes"}
                {line.credits !== null && ` · ${line.credits} credits`}
                {text && <p>{text}</p>}
              </li>;
            })}
          </ul> : !quote.issue && <p>No lines need synthesis.</p>}
          <ErrorMessage message={quote.issue ?? undefined} />
          {!quote.issue && requests.length === 0 && quote.lines.length > 0 && <div className="actions">
            <label className="field"><span>Authorize up to (credits)</span>
              <input type="number" min={1} step={1} value={cap} onChange={event => setCap(event.target.value)} />
            </label>
            <button type="button" className="button primary"
              disabled={!Number.isSafeInteger(capValue) || capValue < 1 || capValue < (quote.credits ?? Infinity)}
              onClick={confirm}>{name}</button>
          </div>}
        </>}
      </fieldset>}
    </section>
  );
}
