import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import type { Library, Mode, Project, Summary } from "./api";
import { ErrorMessage, errorMessage, ModeField } from "./components";
import { ProjectEditor } from "./editor";
import { BrowseProject } from "./project-browser";
import { OpenScript } from "./script-editor";
import { VideoEditor } from "./video-editor";
import "./studio.css";

function currentRoute() {
  const hash = window.location.hash;
  if (hash === "#new") return "new";
  return /^#project\/([0-9a-f]{64}(?:\/browse\/(?:assets|cast)|\/[A-Za-z0-9][A-Za-z0-9_-]*(?:\/video)?)?)$/.exec(hash)?.[1] ?? "library";
}

function CreateProject({ onCreate }: { onCreate: (project: Project) => void }) {
  const [title, setTitle] = useState("");
  const [mode, setMode] = useState<Mode>("manual");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const creating = useRef(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (creating.current || !title.trim()) return;
    creating.current = true;
    setBusy(true);
    setError(undefined);
    try {
      onCreate(await api.create(title.trim(), mode));
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      creating.current = false;
      setBusy(false);
    }
  }

  return (
    <>
      <header className="page-header"><h1>New project</h1></header>
      <section className="panel create-panel" aria-label="New project details">
        <form onSubmit={submit}>
          <fieldset disabled={busy} className="form-stack">
            <label className="field">
              <span>Project title</span>
              <input autoFocus required maxLength={200} value={title} onChange={event => setTitle(event.target.value)} />
            </label>
            <ModeField value={mode} onChange={setMode} />
            <ErrorMessage message={error} />
            <div className="actions">
              <button className="button primary" disabled={!title.trim()}>{busy ? "Creating…" : "Create project"}</button>
              <a className="button quiet" href="#library">Cancel</a>
            </div>
          </fieldset>
        </form>
      </section>
    </>
  );
}

function OpenProject({ id, onUpdate }: { id: string; onUpdate: (project: Project) => void }) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Project | string>();

  useEffect(() => {
    const controller = new AbortController();
    api.get(id, controller.signal).then(project => {
      if (!controller.signal.aborted) setResult(project);
    }).catch(error => {
      if (!controller.signal.aborted) setResult(errorMessage(error));
    });
    return () => controller.abort();
  }, [id, attempt]);

  if (typeof result === "string") {
    return (
      <>
        <header className="page-header"><h1>Open project</h1></header>
        <ErrorMessage message={result} />
        <button className="button secondary" onClick={() => { setResult(undefined); setAttempt(value => value + 1); }}>
          Try again
        </button>
      </>
    );
  }

  if (!result) return <p role="status">Opening project…</p>;
  return <ProjectEditor initialProject={result} onUpdate={onUpdate} />;
}

function App() {
  const [route, setRoute] = useState(currentRoute);
  const [projectId, episodeId, browsePage] = route.split("/");
  const activeHash = useRef(window.location.hash);
  const scriptDirty = useRef(false);
  const setScriptDirty = useCallback((dirty: boolean) => { scriptDirty.current = dirty; }, []);
  const [library, setLibrary] = useState<Library>();
  const [refresh, setRefresh] = useState(0);
  const [listError, setListError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const changedProjects = useRef(new Map<string, Summary>());

  useEffect(() => {
    function syncRoute() {
      if (window.location.hash === activeHash.current) return;
      if (scriptDirty.current && !window.confirm("Leave this page and discard your unsaved changes?")) {
        window.history.replaceState(null, "", activeHash.current);
        return;
      }
      scriptDirty.current = false;
      activeHash.current = window.location.hash;
      setRoute(currentRoute());
    }
    window.addEventListener("hashchange", syncRoute);
    return () => window.removeEventListener("hashchange", syncRoute);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    changedProjects.current.clear();
    api.list(controller.signal).then(library => {
      if (!controller.signal.aborted) {
        const projects = new Map(library.projects.map(project => [project.id, project]));
        for (const [id, project] of changedProjects.current) projects.set(id, project);
        setLibrary({ ...library, projects: sortProjects([...projects.values()]) });
      }
    }).catch(error => {
      if (!controller.signal.aborted) setListError(errorMessage(error));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [refresh]);

  function refreshProjects() {
    setListError(undefined);
    setLoading(true);
    setRefresh(value => value + 1);
  }

  function recordProject({ id, title, mode }: Summary) {
    const summary = { id, title, mode };
    changedProjects.current.set(id, summary);
    setLibrary(current => ({
      issues: current?.issues ?? [],
      projects: sortProjects([...(current?.projects.filter(project => project.id !== id) ?? []), summary]),
    }));
  }

  function openCreated(project: Project) {
    recordProject(project);
    window.location.hash = `project/${project.id}`;
    setRoute(project.id);
  }

  const projects = library?.projects ?? [];

  return (
    <div className="studio">
      <a className="skip-link" href="#studio-main" onClick={event => {
        event.preventDefault();
        document.getElementById("studio-main")?.focus();
      }}>Skip to content</a>
      <aside className="sidebar">
        <a className="brand" href="#library">
          <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
          <span>Audiobook<span className="brand-studio"> Studio</span></span>
        </a>
        <nav className="library-nav" aria-label="Project library">
          <div className="library-heading">
            <h2>Projects</h2>
            <a className="library-add" href="#new" aria-current={route === "new" ? "page" : undefined}>+ New project</a>
          </div>
          {projects.length > 0 ? (
            <ul className="project-list">
              {projects.map(({ id, title }) => (
                <li key={id}><a href={`#project/${id}`} aria-current={projectId === id ? "page" : undefined}>{title}</a></li>
              ))}
            </ul>
          ) : !loading && !listError && <p className="library-empty">No projects in this workspace.</p>}
          {loading && <p className="library-empty" role="status">Loading projects…</p>}
          {listError && <p className="library-empty" role="alert">{listError}</p>}
          {!!library?.issues.length && (
            <details className="library-issues">
              <summary>{library.issues.length} {library.issues.length === 1 ? "unavailable project" : "unavailable projects"}</summary>
              <ul>{library.issues.map(issue => <li key={issue.id}>{issue.message}</li>)}</ul>
            </details>
          )}
          <button className="refresh" disabled={loading} onClick={refreshProjects}>Refresh projects</button>
        </nav>
      </aside>
      <main className="workspace" id="studio-main" tabIndex={-1}>
        <div className="workspace-content">
          {route === "new" ? <CreateProject onCreate={openCreated} /> : route === "library" ? (
            <>
              <header className="page-header"><h1>Project library</h1></header>
              <section className="panel welcome-panel" aria-labelledby="welcome-title">
                <h2 id="welcome-title">{projects.length ? "Open a project" : "Start an audiobook"}</h2>
                <p>{projects.length ? "Choose a project from your workspace library." : "Create a project to organize your cast and episodes."}</p>
                <a className="button primary" href="#new">New project</a>
              </section>
            </>
          ) : projectId && (browsePage === "assets" || browsePage === "cast") ? (
            <BrowseProject key={route} project={projectId} page={browsePage} />
          ) : episodeId && projectId && browsePage === "video" ? (
            <VideoEditor key={route} project={projectId} episode={episodeId} onDirty={setScriptDirty} />
          ) : episodeId && projectId ? (
            <OpenScript key={route} project={projectId} episode={episodeId} onDirty={setScriptDirty} />
          ) : <OpenProject key={route} id={route} onUpdate={recordProject} />}
        </div>
      </main>
    </div>
  );
}

function sortProjects(projects: Summary[]) {
  return projects.sort((left, right) => left.title.localeCompare(right.title) || left.id.localeCompare(right.id));
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);
