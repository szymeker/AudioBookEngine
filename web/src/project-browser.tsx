import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError } from "./api";
import type { AssetBrowser, CastBrowser, Episode, ProjectAsset, ProjectCastMember } from "./api";
import { assetFileTypes, assetIdFromFilename, ErrorMessage, errorMessage, identifierPattern } from "./components";
import { ProjectNavigation } from "./project-navigation";

type OnPlay = (player: HTMLAudioElement) => void;

function AddAssetForm({ project, episodes, onAdded, onCancel }: {
  project: string;
  episodes: Episode[];
  onAdded: (asset: ProjectAsset) => void;
  onCancel: () => void;
}) {
  const [file, setFile] = useState<File>();
  const [name, setName] = useState("");
  const [episode, setEpisode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const staged = useRef<string>(null);
  const saving = useRef(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || !name || saving.current) return;
    saving.current = true;
    setBusy(true);
    setError(undefined);
    try {
      staged.current ??= (await api.uploadAudio(project, file)).id;
      onAdded(await api.addAsset(project, name, staged.current, episode || undefined));
    } catch (error) {
      if (error instanceof ApiError && error.code === "media_not_found") staged.current = null;
      setError(errorMessage(error));
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-label="New asset">
      <form onSubmit={submit}>
        <fieldset className="form-stack" disabled={busy}>
          <label className="field audio-file">
            <span>Audio file (WAV or MP3)</span>
            <input autoFocus type="file" accept={assetFileTypes} required onChange={event => {
              const next = event.target.files?.[0];
              if (!name || (file && name === assetIdFromFilename(file.name))) {
                setName(next ? assetIdFromFilename(next.name) : "");
              }
              setFile(next);
              setError(undefined);
              staged.current = null;
            }} />
          </label>
          <label className="field audio-file">
            <span>Asset ID</span>
            <input required pattern={identifierPattern} value={name} onChange={event => setName(event.target.value)} />
            <small>Letters, numbers, underscores and hyphens. Start with a letter or number.</small>
          </label>
          {!!episodes.length && (
            <label className="field audio-file">
              <span>Namespace</span>
              <select value={episode} onChange={event => setEpisode(event.target.value)}>
                <option value="">General</option>
                {episodes.map(item => <option key={item.id} value={item.id}>{item.title} ({item.id})</option>)}
              </select>
            </label>
          )}
          <ErrorMessage message={error} />
          <div className="actions">
            <button type="submit" className="button primary" disabled={!file || !name}>{busy ? "Adding…" : "Add asset"}</button>
            <button type="button" className="button quiet" onClick={onCancel}>Cancel</button>
          </div>
        </fieldset>
      </form>
    </section>
  );
}

function AudioPlayer({ url, label, onPlay }: { url: string; label: string; onPlay: OnPlay }) {
  const [failed, setFailed] = useState(false);
  return (
    <>
      <audio src={url} controls preload="none" aria-label={label} onPlay={event => onPlay(event.currentTarget)}
        onError={() => setFailed(true)} />
      {failed && <p className="browser-meta" role="alert">Could not play this audio.</p>}
    </>
  );
}

function CueReference({ project, episode, scene, cue }: { project: string; episode: Episode; scene: string; cue: string }) {
  return (
    <span className="browser-meta">
      <a href={`#project/${project}/${episode.id}`}>{episode.title}</a> · {scene} · {cue}
    </span>
  );
}

function AssetCard({ project, episode, asset, onPlay }: {
  project: string; episode?: string; asset: ProjectAsset; onPlay: OnPlay;
}) {
  return (
    <article className="panel browser-card">
      <h3>{asset.id}</h3>
      {asset.file_name && <p className="browser-meta">{asset.file_name}</p>}
      {asset.prompt && <p className="browser-text">{asset.prompt}</p>}
      {asset.local_audio && (
        <AudioPlayer url={api.assetUrl(project, asset.id, episode)} label={`Play ${asset.id}`} onPlay={onPlay} />
      )}
      {asset.file_name && !asset.local_audio && <p className="browser-meta">Local audio file unavailable.</p>}
      {!asset.file_name && !asset.versions.length && <p className="browser-meta">No generated audio yet.</p>}
      {!!asset.versions.length && (
        <ul className="browser-audio-list">
          {asset.versions.map(version => (
            <li key={version.id}>
              <span>Take {version.id}</span>
              <small>{version.current ? "Current prompt" : "Archived"}</small>
              <AudioPlayer url={api.takeUrl(project, version.id)} label={`Play ${asset.id}, take ${version.id}`} onPlay={onPlay} />
            </li>
          ))}
        </ul>
      )}
      {!!asset.rooms.length && <p className="browser-meta">Impulse response for {asset.rooms.join(", ")}</p>}
      {!!asset.uses.length && (
        <ul className="browser-uses" aria-label="Script uses">
          {asset.uses.map(use => (
            <li key={`${use.episode.id}/${use.scene_id}/${use.cue_id}`}>
              <CueReference project={project} episode={use.episode} scene={use.scene_id} cue={use.cue_id} /> · {use.kind}
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

function AssetGroup({ project, episode, assets, onPlay }: {
  project: string; episode?: Episode; assets: ProjectAsset[]; onPlay: OnPlay;
}) {
  const headingId = episode ? `assets-episode-${episode.id}` : "assets-general";
  return (
    <section className="asset-group" aria-labelledby={headingId}>
      <h2 id={headingId}>
        {episode ? <a href={`#project/${project}/${episode.id}`}>{episode.title}</a> : "General"}
      </h2>
      {assets.length ? assets.map(asset => (
        <AssetCard key={asset.id} project={project} episode={episode?.id} asset={asset} onPlay={onPlay} />
      )) : <p className="browser-meta">No assets yet.</p>}
    </section>
  );
}

function CastCard({ project, member, onPlay }: { project: string; member: ProjectCastMember; onPlay: OnPlay }) {
  return (
    <article className="panel browser-card">
      <h2>{member.name}</h2>
      <p className="browser-meta">{member.id}{member.voice && ` · Voice ${member.voice}`}</p>
      {member.lines.length ? (
        <ul className="browser-lines">
          {member.lines.map(line => (
            <li key={`${line.episode.id}/${line.scene_id}/${line.cue_id}`}>
              <p className="browser-meta">
                <CueReference project={project} episode={line.episode} scene={line.scene_id} cue={line.cue_id} />
                {line.emotion ? ` · ${line.emotion}` : " · Recording"}
              </p>
              <p className="browser-text">{line.text}</p>
              {line.takes.length ? (
                <ul className="browser-audio-list">
                  {line.takes.map(take => (
                    <li key={take.id}>
                      <span>Take {take.id} · {take.label ?? (take.origin === "synthesis" ? "Synthesized" : "Recording")}</span>
                      {take.id === line.active_id && <small>{line.locked ? "Selected and locked" : "Current take"}</small>}
                      {take.compatible === false && <small>Earlier version</small>}
                      <AudioPlayer url={api.takeUrl(project, take.id)} onPlay={onPlay}
                        label={`Play ${member.name}, ${line.episode.title}, ${line.cue_id}, take ${take.id}`} />
                    </li>
                  ))}
                </ul>
              ) : <p className="browser-meta">No takes yet.</p>}
            </li>
          ))}
        </ul>
      ) : <p className="browser-meta">No scripted lines yet.</p>}
    </article>
  );
}

export function BrowseProject({ project, page }: { project: string; page: "assets" | "cast" }) {
  const [result, setResult] = useState<AssetBrowser | CastBrowser>();
  const [error, setError] = useState<string>();
  const [attempt, setAttempt] = useState(0);
  const [addingAsset, setAddingAsset] = useState(false);
  const [status, setStatus] = useState("");
  const playing = useRef<HTMLAudioElement>(null);
  const title = page === "assets" ? "Assets" : "Cast";

  useEffect(() => {
    const controller = new AbortController();
    api[page](project, controller.signal).then(result => {
      if (!controller.signal.aborted) setResult(result);
    }).catch(error => {
      if (!controller.signal.aborted) setError(errorMessage(error));
    });
    return () => controller.abort();
  }, [page, project, attempt]);

  function onPlay(player: HTMLAudioElement) {
    if (playing.current !== player) playing.current?.pause();
    playing.current = player;
  }

  function addAsset(asset: ProjectAsset) {
    setAddingAsset(false);
    setAttempt(value => value + 1);
    setStatus(`Asset ${asset.id} added.`);
  }

  return (
    <>
      <header className="page-header">
        <div className="collection-heading">
          <h1>{title}</h1>
          {result && "assets" in result && !addingAsset && (
            <button type="button" className="button primary" onClick={() => { setStatus(""); setAddingAsset(true); }}>
              + Add asset
            </button>
          )}
        </div>
        {result && <p>{result.title}</p>}
        <ProjectNavigation project={project} current={page} />
      </header>
      {error ? (
        <>
          <ErrorMessage message={error} />
          <button className="button secondary" onClick={() => { setError(undefined); setAttempt(value => value + 1); }}>
            Try again
          </button>
        </>
      ) : !result ? <p role="status">Loading {title.toLowerCase()}…</p> : (
        <div className="browser-list">
          {addingAsset && "assets" in result && (
            <AddAssetForm project={project} episodes={result.episode_assets.map(group => group.episode)}
              onAdded={addAsset} onCancel={() => setAddingAsset(false)} />
          )}
          {!!status && <p role="status">{status}</p>}
          {!!result.script_issues.length && (
            <section className="panel">
              <h2>Scripts that need review</h2>
              <p>Some cue information may be incomplete.</p>
              <ul className="browser-uses">
                {result.script_issues.map(episode => (
                  <li key={episode.id}><a href={`#project/${project}/${episode.id}`}>{episode.title}</a></li>
                ))}
              </ul>
            </section>
          )}
          {"assets" in result ? (
            <>
              <AssetGroup project={project} assets={result.assets} onPlay={onPlay} />
              {result.episode_assets.map(group => (
                <AssetGroup key={group.episode.id} project={project} episode={group.episode} assets={group.assets} onPlay={onPlay} />
              ))}
            </>
          ) : result.cast.length ? result.cast.map(member => (
            <CastCard key={member.id} project={project} member={member} onPlay={onPlay} />
          )) : <p className="panel">This project has no cast members yet.</p>}
        </div>
      )}
    </>
  );
}
