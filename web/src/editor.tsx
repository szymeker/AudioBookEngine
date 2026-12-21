import { Fragment, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError, modeLabels } from "./api";
import type { CastMember, Episode, Mode, Project } from "./api";
import { ErrorMessage, errorMessage, identifierPattern, ModeField } from "./components";
import { ProjectNavigation } from "./project-navigation";

type Section = "settings" | "episodes" | "cast";
type Save = (section: Section, update: () => Promise<Project>, message: string) => Promise<boolean>;

interface SectionProps {
  project: Project;
  blocked: boolean;
  error?: string;
  save: Save;
}

function Settings({ project, blocked, error, save }: SectionProps) {
  const [title, setTitle] = useState(project.title);
  const [mode, setMode] = useState<Mode>(project.mode);
  const titleChanged = title !== project.title && title.trim() !== project.title;
  const changed = titleChanged || mode !== project.mode;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!title.trim() || !changed) return;
    const changes: Partial<Pick<Project, "title" | "mode">> = {};
    if (titleChanged) changes.title = title.trim();
    if (mode !== project.mode) changes.mode = mode;
    const saved = await save("settings", () => api.update(project, changes), "Project settings saved.");
    if (saved && titleChanged) setTitle(title.trim());
  }

  return (
    <section className="panel settings-panel" aria-labelledby="settings-title">
      <h2 id="settings-title">Project settings</h2>
      <form onSubmit={submit}>
        <fieldset className="settings-form" disabled={blocked}>
          <label className="field">
            <span>Project title</span>
            <input required maxLength={Math.max(200, project.title.length)} value={title} onChange={event => setTitle(event.target.value)} />
          </label>
          <ModeField value={mode} onChange={setMode} />
          <button className="button primary" disabled={!changed || !title.trim()}>Save settings</button>
        </fieldset>
        <ErrorMessage message={error} />
      </form>
    </section>
  );
}

function EpisodeForm({ episode, blocked, onCancel, onSave }: {
  episode?: Episode;
  blocked: boolean;
  onCancel: () => void;
  onSave: (episode: Episode) => void;
}) {
  const [id, setId] = useState(episode?.id ?? "");
  const [title, setTitle] = useState(episode?.title ?? "");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (title.trim()) onSave({ id, title: title.trim() });
  }

  return (
    <form className="inline-form" onSubmit={submit}>
      <fieldset disabled={blocked} className="form-stack">
        <label className="field">
          <span>Episode title</span>
          <input autoFocus required maxLength={200} value={title} onChange={event => setTitle(event.target.value)} />
        </label>
        {!episode && (
          <label className="field">
            <span>Episode ID</span>
            <input required maxLength={80} pattern={identifierPattern} placeholder="CHAPTER01"
              value={id} onChange={event => setId(event.target.value)} />
            <small>Letters, numbers, underscores and hyphens. Start with a letter or number.</small>
          </label>
        )}
        <div className="actions">
          <button className="button primary" disabled={!id || !title.trim()}>{episode ? "Save episode title" : "Create episode"}</button>
          <button className="button quiet" type="button" onClick={onCancel}>Cancel</button>
        </div>
      </fieldset>
    </form>
  );
}

function Episodes({ project, blocked, error, save }: SectionProps) {
  const [editing, setEditing] = useState<string>();
  const adding = editing === "";

  function move(index: number, offset: number) {
    const order = project.episodes.map(episode => episode.id);
    const [id] = order.splice(index, 1);
    if (id === undefined) return;
    order.splice(index + offset, 0, id);
    void save("episodes", () => api.reorder(project, order), "Episode order saved.");
  }

  async function submit(episode: Episode) {
    const update = adding ? () => api.addEpisode(project, episode) : () => api.renameEpisode(project, episode);
    if (await save("episodes", update, adding ? "Episode added." : "Episode title saved.")) {
      setEditing(undefined);
    }
  }

  return (
    <section className="panel collection" aria-labelledby="episodes-title">
      <header className="collection-heading">
        <h2 id="episodes-title">Episodes</h2>
        <button className="button secondary" disabled={blocked || editing !== undefined} onClick={() => setEditing("")}>
          + Add episode
        </button>
      </header>
      <ErrorMessage message={error} />
      {adding && <EpisodeForm blocked={blocked} onCancel={() => setEditing(undefined)} onSave={submit} />}
      {!project.episodes.length && !adding && <p className="empty-collection">Add the first chapter or episode to set your running order.</p>}
      <ul className="collection-list">
        {project.episodes.map((episode, index) => (
          <li key={episode.id}>
            {editing === episode.id ? (
              <EpisodeForm episode={episode} blocked={blocked} onCancel={() => setEditing(undefined)} onSave={submit} />
            ) : (
              <div className="item-row">
                <div className="item-text"><strong>{episode.title}</strong><span>{episode.id}</span></div>
                <div className="item-actions">
                  <a className="button quiet compact" href={`#project/${project.id}/${episode.id}`}
                    aria-label={`Edit script for ${episode.title}`}>Script</a>
                  <a className="button quiet compact" href={`#project/${project.id}/${episode.id}/video`}
                    aria-label={`Edit video for ${episode.title}`}>Video</a>
                  <button className="button quiet compact" disabled={blocked || editing !== undefined}
                    aria-label={`Rename ${episode.title}`} onClick={() => setEditing(episode.id)}>Rename</button>
                  <button className="button step-button" title="Move up" aria-label={`Move ${episode.title} up`}
                    disabled={blocked || editing !== undefined || index === 0} onClick={() => move(index, -1)}>↑</button>
                  <button className="button step-button" title="Move down" aria-label={`Move ${episode.title} down`}
                    disabled={blocked || editing !== undefined || index === project.episodes.length - 1}
                    onClick={() => move(index, 1)}>↓</button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function CastForm({ memberId, member, blocked, onCancel, onSave }: {
  memberId?: string;
  member?: CastMember;
  blocked: boolean;
  onCancel: () => void;
  onSave: (id: string, member: CastMember) => void;
}) {
  const [id, setId] = useState(memberId ?? "");
  const [name, setName] = useState(member?.name ?? "");
  const [voice, setVoice] = useState(member?.voice ?? "");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (name.trim()) onSave(id, { name: name.trim(), voice: voice.trim() || null });
  }

  return (
    <form className="inline-form" onSubmit={submit}>
      <fieldset className="form-stack" disabled={blocked}>
        <label className="field">
          <span>Character name</span>
          <input autoFocus required value={name} onChange={event => setName(event.target.value)} />
        </label>
        {!memberId && (
          <label className="field">
            <span>Character ID</span>
            <input required pattern={identifierPattern} placeholder="narrator" value={id}
              onChange={event => setId(event.target.value)} />
            <small>Letters, numbers, underscores and hyphens. Start with a letter or number.</small>
          </label>
        )}
        <label className="field">
          <span>Voice ID <small>(optional)</small></span>
          <input value={voice} onChange={event => setVoice(event.target.value)} />
        </label>
        <div className="actions">
          <button className="button primary" disabled={!id || !name.trim()}>{memberId ? "Save character" : "Create character"}</button>
          <button className="button quiet" type="button" onClick={onCancel}>Cancel</button>
        </div>
      </fieldset>
    </form>
  );
}

function Cast({ project, blocked, error, save }: SectionProps) {
  const [editing, setEditing] = useState<string>();
  const [removing, setRemoving] = useState<string>();
  const [duplicate, setDuplicate] = useState<string>();
  const busy = blocked || editing !== undefined || removing !== undefined;
  const adding = editing === "";

  function cancelEdit() {
    setEditing(undefined);
    setDuplicate(undefined);
  }

  async function submit(id: string, member: CastMember) {
    if (adding && Object.hasOwn(project.cast, id)) {
      setDuplicate("A character with this ID already exists.");
      return;
    }
    setDuplicate(undefined);
    const cast = { ...project.cast, [id]: member };
    if (await save("cast", () => api.update(project, { cast }), adding ? "Character added." : "Character saved.")) {
      setEditing(undefined);
    }
  }

  async function remove(id: string) {
    const cast = { ...project.cast };
    delete cast[id];
    if (await save("cast", () => api.update(project, { cast }), "Character removed.")) setRemoving(undefined);
  }

  const members = Object.entries(project.cast);

  return (
    <section className="panel collection" aria-labelledby="cast-title">
      <header className="collection-heading">
        <h2 id="cast-title">Cast</h2>
        <button className="button secondary" disabled={busy} onClick={() => setEditing("")}>+ Add character</button>
      </header>
      <ErrorMessage message={duplicate ?? error} />
      {adding && <CastForm blocked={blocked} onCancel={cancelEdit} onSave={submit} />}
      {!members.length && !adding && <p className="empty-collection">Add the narrator and other speaking roles.</p>}
      <ul className="collection-list">
        {members.map(([id, member]) => (
          <li key={id}>
            {editing === id ? (
              <CastForm memberId={id} member={member} blocked={blocked} onCancel={cancelEdit} onSave={submit} />
            ) : removing === id ? (
              <div className="inline-form">
                <p>Remove {member.name} from the cast?</p>
                <div className="actions">
                  <button className="button danger" disabled={blocked} onClick={() => remove(id)}>Remove character</button>
                  <button className="button quiet" disabled={blocked} onClick={() => setRemoving(undefined)}>Cancel</button>
                </div>
              </div>
            ) : (
              <div className="item-row">
                <div className="item-text"><strong>{member.name}</strong><span>{id}</span></div>
                <div className="item-actions">
                  <button className="button quiet compact" disabled={busy} aria-label={`Edit ${member.name}`}
                    onClick={() => setEditing(id)}>Edit</button>
                  <button className="button quiet compact" disabled={busy} aria-label={`Remove ${member.name}`}
                    onClick={() => setRemoving(id)}>Remove</button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function diskDifferences(before: Project, disk: Project) {
  function episodeList(project: Project) {
    return project.episodes.map(episode => `${episode.title} (${episode.id})`).join(", ");
  }

  function castList(project: Project) {
    return Object.entries(project.cast).sort(([left], [right]) => left.localeCompare(right))
      .map(([id, member]) => `${member.name} (${id}${member.voice ? `, voice ${member.voice}` : ""})`).join(", ");
  }

  return [
    { field: "Title", before: before.title, disk: disk.title },
    { field: "Production mode", before: modeLabels[before.mode], disk: modeLabels[disk.mode] },
    { field: "Episode order and titles", before: episodeList(before), disk: episodeList(disk) },
    { field: "Cast", before: castList(before), disk: castList(disk) },
  ].filter(change => change.before !== change.disk);
}

export function ProjectEditor({ initialProject, onUpdate }: {
  initialProject: Project;
  onUpdate: (project: Project) => void;
}) {
  const [project, setProject] = useState(initialProject);
  const [formsVersion, setFormsVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState<{ section: Section; message: string }>();
  const [conflict, setConflict] = useState<{ disk?: Project; error?: string }>();
  const saving = useRef(false);
  const conflictHeading = useRef<HTMLHeadingElement>(null);

  function adopt(updated: Project) {
    setProject(updated);
    onUpdate(updated);
  }

  async function compareDisk() {
    setConflict({});
    try {
      setConflict({ disk: await api.get(project.id) });
    } catch (error) {
      setConflict({ error: errorMessage(error) });
    }
    requestAnimationFrame(() => conflictHeading.current?.focus());
  }

  const save: Save = async (section, update, message) => {
    if (saving.current || conflict) return false;
    saving.current = true;
    setBusy(true);
    setError(undefined);
    setStatus("Saving…");
    try {
      adopt(await update());
      setStatus(message);
      return true;
    } catch (error) {
      setStatus("");
      if (error instanceof ApiError && error.code === "revision_conflict") {
        await compareDisk();
      } else {
        setError({ section, message: errorMessage(error) });
      }
      return false;
    } finally {
      saving.current = false;
      setBusy(false);
    }
  };

  function sectionProps(section: Section): SectionProps {
    return { project, blocked: busy || !!conflict, error: error?.section === section ? error.message : undefined, save };
  }

  const differences = conflict?.disk ? diskDifferences(project, conflict.disk) : [];
  const episodes = project.episodes.length;
  const castSize = Object.keys(project.cast).length;

  return (
    <>
      <header className="page-header project-header">
        <div>
          <h1>{project.title}</h1>
          <p>{episodes} {episodes === 1 ? "episode" : "episodes"} · {castSize} {castSize === 1 ? "cast member" : "cast members"}</p>
          <ProjectNavigation project={project.id} current="overview" />
        </div>
        <p className="save-status" role="status">{status}</p>
      </header>
      {conflict && (
        <section className="panel conflict-panel" aria-labelledby="conflict-title">
          <h2 id="conflict-title" ref={conflictHeading} tabIndex={-1}>Project changed on disk</h2>
          <p>Your edit is still in the form. Review the saved changes before loading the disk version.</p>
          {conflict.disk ? (
            <>
              {differences.length ? (
                <dl className="comparison">
                  {differences.map(change => (
                    <div key={change.field}>
                      <dt>{change.field}</dt>
                      <dd><span>When opened</span>{change.before || "—"}</dd>
                      <dd><span>On disk</span>{change.disk || "—"}</dd>
                    </div>
                  ))}
                </dl>
              ) : <p>The version changed. The library fields shown here are the same.</p>}
              <button className="button secondary" onClick={() => {
                if (!conflict.disk) return;
                adopt(conflict.disk);
                setFormsVersion(version => version + 1);
                setConflict(undefined);
                setStatus("Disk version loaded.");
              }}>Load disk version and discard draft</button>
            </>
          ) : conflict.error ? (
            <><ErrorMessage message={conflict.error} /><button className="button secondary" onClick={compareDisk}>Try again</button></>
          ) : <p role="status">Reading the disk version…</p>}
        </section>
      )}
      <Fragment key={formsVersion}>
        <Settings {...sectionProps("settings")} />
        <div className="collections">
          <Episodes {...sectionProps("episodes")} />
          <Cast {...sectionProps("cast")} />
        </div>
      </Fragment>
    </>
  );
}
