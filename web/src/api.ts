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

interface FieldIssue {
  path: (string | number)[];
  message: string;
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
};
