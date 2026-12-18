export type Mode = "manual" | "hybrid" | "automatic";

export const modeLabels: Record<Mode, string> = {
  manual: "Manual recordings",
  hybrid: "Hybrid",
  automatic: "Automatic",
};

export interface CastMember {
  name: string;
  voice: string | null;
}

export interface Episode {
  id: string;
  title: string;
}

export interface Summary {
  id: string;
  title: string;
  mode: Mode;
}

export interface Project extends Summary {
  revision: string;
  cast: Record<string, CastMember>;
  episodes: Episode[];
}

export interface Library {
  projects: Summary[];
  issues: { id: string; code: string; message: string }[];
}

export interface FieldIssue {
  path: (string | number)[];
  message: string;
  line: number | null;
}

export type CueType = "dialogue" | "recording" | "pause" | "environment" | "sfx" | "ambience" | "music";
type ClipMode = "sequential" | "overlay";

export interface Cue {
  id: string;
  type: CueType;
  origin?: { line: number; end_line: number } | null;
  character?: string;
  emotion?: string;
  text?: string;
  transcript?: string;
  duration_ms?: number | null;
  environment?: string;
  asset?: string;
  mode?: ClipMode;
  anchor?: { event: string; point?: "start" | "end"; offset_ms?: number } | null;
}

export interface Scene {
  id: string;
  environment: string;
  events: Cue[];
  directions?: { line: number; end_line: number; text: string }[];
}

export interface Production {
  schema_version: 1;
  episode: string;
  title: string;
  language: string;
  scenes: Scene[];
}

export interface ScriptOptions {
  speakers: Record<string, string>;
  emotions: string[];
  environments: string[];
  assets: string[];
}

export interface EpisodeScript {
  title: string;
  revision: string;
  production: Production | null;
  yaml: string | null;
  options: ScriptOptions;
  issues: FieldIssue[];
}

export class ApiError extends Error {
  constructor(public code: string, message: string, public fields: FieldIssue[] = []) {
    super(message);
  }
}

async function request<T>(path: string, signal?: AbortSignal, method = "GET", body?: object): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      signal,
      method,
      headers: body ? { "Content-Type": "application/json", "X-Audiobook-Studio": "1" } : undefined,
      body: body && JSON.stringify(body),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("connection", "Could not reach Audiobook Studio. Check that the local launcher is running.");
  }

  if (!response.ok) {
    const data = await response.json().catch(() => null);
    if (data?.error?.message) {
      throw new ApiError(data.error.code, data.error.message, data.error.fields);
    }
    throw new ApiError("request_failed", `Studio returned HTTP ${response.status}.`);
  }

  return response.json();
}

function projectPath(id: string) {
  return `/projects/${encodeURIComponent(id)}`;
}

function scriptPath(id: string, episode: string) {
  return `${projectPath(id)}/episodes/${encodeURIComponent(episode)}/script`;
}

export const api = {
  list: (signal?: AbortSignal) => request<Library>("/projects", signal),
  get: (id: string, signal?: AbortSignal) => request<Project>(projectPath(id), signal),
  create: (title: string, mode: Mode) => request<Project>("/projects", undefined, "POST", { title, mode }),
  update: (project: Project, changes: Partial<Pick<Project, "title" | "mode" | "cast">>) =>
    request<Project>(projectPath(project.id), undefined, "PATCH", { revision: project.revision, ...changes }),
  addEpisode: (project: Project, episode: Episode) =>
    request<Project>(`${projectPath(project.id)}/episodes`, undefined, "POST", { revision: project.revision, ...episode }),
  renameEpisode: (project: Project, episode: Episode) =>
    request<Project>(`${projectPath(project.id)}/episodes/${encodeURIComponent(episode.id)}`, undefined, "PATCH", {
      revision: project.revision, title: episode.title,
    }),
  reorder: (project: Project, episodeIds: string[]) =>
    request<Project>(`${projectPath(project.id)}/episodes/order`, undefined, "PUT", {
      revision: project.revision, episode_ids: episodeIds,
    }),
  getScript: (id: string, episode: string, signal?: AbortSignal) =>
    request<EpisodeScript>(scriptPath(id, episode), signal),
  saveScript: (id: string, episode: string, revision: string, production: Production, markdown?: string) =>
    request<EpisodeScript>(scriptPath(id, episode), undefined, "PUT", { revision, production, markdown }),
  importScript: (id: string, episode: string, format: "markdown" | "yaml", text: string, markdown?: string) =>
    request<{ production: Production; issues: FieldIssue[] }>(
      `${scriptPath(id, episode)}/import`, undefined, "POST", { format, text, markdown },
    ),
};
