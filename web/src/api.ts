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
  required_recording?: boolean;
  transcript?: string;
  duration_ms?: number | null;
  environment?: string;
  asset?: string;
  description?: string | null;
  mode?: ClipMode;
  anchor?: { event: string; point?: "start" | "end"; offset_ms?: number } | null;
  gain_db?: number;
  delay_ms?: number;
  pause_after_ms?: number;
  fade_in_ms?: number;
  fade_out_ms?: number;
  loop?: boolean;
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
  asset_wavs: Record<string, boolean>;
  asset_durations_ms: Record<string, number>;
  sound_effects: string[];
}

export interface EpisodeScript {
  title: string;
  revision: string;
  production: Production | null;
  yaml: string | null;
  options: ScriptOptions;
  issues: FieldIssue[];
  mode: Mode;
}

export interface SoundEffect {
  text: string;
  duration_ms: number;
  model_id: "eleven_text_to_sound_v2" | "eleven_text_to_sound_v3";
  loop: boolean;
}

export interface EffectRequest {
  revision: string;
  name: string;
  sound_effect?: SoundEffect;
}

export interface EffectQuote {
  sound_effect: SoundEffect;
  credits: number | null;
  remaining: number | null;
  take_id: number | null;
  issue: string | null;
}

interface GeneratedEffect {
  take_id: number;
  script: EpisodeScript;
}

export interface Take {
  id: number;
  origin: "override" | "synthesis";
  label: string | null;
  compatible: boolean;
}

export interface CueTakes {
  candidates: Take[];
  active_id: number | null;
  locked: boolean;
  issue: string | null;
}

interface CueLocation {
  episode: Episode;
  scene_id: string;
  cue_id: string;
}

export interface ProjectAsset {
  id: string;
  file_name: string | null;
  local_audio: boolean;
  prompt: string | null;
  versions: { id: number; current: boolean }[];
  uses: (CueLocation & { kind: "sfx" | "ambience" | "music" })[];
  rooms: string[];
}

export interface CastLine extends CueLocation {
  kind: "dialogue" | "recording";
  text: string;
  emotion: string | null;
  takes: (Omit<Take, "compatible"> & { compatible: boolean | null })[];
  active_id: number | null;
  locked: boolean;
}

export interface ProjectCastMember extends CastMember {
  id: string;
  lines: CastLine[];
}

interface ProjectBrowser extends Summary {
  script_issues: Episode[];
}

export interface AssetBrowser extends ProjectBrowser {
  assets: ProjectAsset[];
  episode_assets: { episode: Episode; assets: ProjectAsset[] }[];
}

export interface CastBrowser extends ProjectBrowser {
  cast: ProjectCastMember[];
}

export interface CueRange {
  id: string;
  type: CueType;
  start: number;
  end: number;
}

export interface Audition {
  audio: Blob;
  duration: number;
  peaks: number[];
  ranges: CueRange[];
  issues: string[];
}

export interface Quote {
  id: string;
  lines: { id: string; variants: number; credits: number | null }[];
  credits: number | null;
  remaining: number | null;
  price: string | null;
  currency: string | null;
  issue: string | null;
}

export interface SynthesisJob {
  id: string;
  status: "review" | "running" | "cancelling" | "cancelled" | "completed" | "failed";
  message: string | null;
}

export interface OutstandingSynthesis {
  id: number;
  episode: string;
  line_id: string;
  submitted_at: string;
  estimated_credits: number;
  reported_credits: number | null;
  provider_request_id: string | null;
  take_id: number | null;
}

export type RenderKind = "scene" | "episode" | "release";

export interface QCReport {
  duration_seconds?: number;
  sample_rate?: number;
  audio?: Record<string, { integrated_lufs: number | null; true_peak_dbtp: number | null }>;
  warnings?: string[];
  qc_errors?: string[];
  silence_review?: { unexplained_intervals: { start_frame: number; end_frame: number }[] };
}

export interface RenderJob {
  id: string;
  kind: RenderKind;
  scene_id: string | null;
  status: "queued" | "running" | "cancelling" | "cancelled" | "completed" | "failed";
  phase: string;
  message: string | null;
  issues: { cue_id: string; message: string }[];
  report: QCReport;
  files: string[];
  build_id: string | null;
  outdated: boolean;
  approved: boolean;
  exported: boolean;
}

export class ApiError extends Error {
  constructor(public code: string, message: string, public fields: FieldIssue[] = []) {
    super(message);
  }
}

async function send(path: string, signal?: AbortSignal, method = "GET", body?: object): Promise<Response> {
  let response: Response;
  try {
    const upload = body instanceof Blob;
    response = await fetch(`/api/v1${path}`, {
      signal,
      method,
      headers: body ? { "Content-Type": upload ? body.type : "application/json", "X-Audiobook-Studio": "1" } : undefined,
      body: upload ? body : body && JSON.stringify(body),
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

  return response;
}

export async function request<T>(path: string, signal?: AbortSignal, method = "GET", body?: object): Promise<T> {
  return (await send(path, signal, method, body)).json();
}

function projectPath(id: string) {
  return `/projects/${encodeURIComponent(id)}`;
}

export function episodePath(id: string, episode: string) {
  return `${projectPath(id)}/episodes/${encodeURIComponent(episode)}`;
}

function scriptPath(id: string, episode: string) {
  return `${episodePath(id, episode)}/script`;
}

function audioPath(id: string, episode: string) {
  return `${episodePath(id, episode)}/audio`;
}

function renderPath(id: string, episode: string) {
  return `${episodePath(id, episode)}/renders`;
}

export const api = {
  list: (signal?: AbortSignal) => request<Library>("/projects", signal),
  get: (id: string, signal?: AbortSignal) => request<Project>(projectPath(id), signal),
  assets: (id: string, signal?: AbortSignal) => request<AssetBrowser>(`${projectPath(id)}/assets`, signal),
  cast: (id: string, signal?: AbortSignal) => request<CastBrowser>(`${projectPath(id)}/cast`, signal),
  assetUrl: (id: string, asset: string, episode?: string) =>
    `/api/v1${projectPath(id)}/assets/${encodeURIComponent(asset)}/audio`
    + (episode ? `?episode_id=${encodeURIComponent(episode)}` : ""),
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
  uploadAudio: (id: string, file: File) => {
    const type = /\.mp3$/i.test(file.name) || file.type === "audio/mpeg" ? "audio/mpeg" : "audio/wav";
    return request<{ id: string }>(`${projectPath(id)}/media`, undefined, "POST", file.slice(0, file.size, type));
  },
  addAsset: (id: string, name: string, media_id: string, episode_id?: string) =>
    request<ProjectAsset>(`${projectPath(id)}/assets`, undefined, "POST", { name, media_id, episode_id }),
  registerAsset: (id: string, episode: string, revision: string, name: string, media_id: string) =>
    request<EpisodeScript>(`${audioPath(id, episode)}/assets`, undefined, "POST", { revision, name, media_id }),
  estimateEffect: (id: string, episode: string, payload: EffectRequest) =>
    request<EffectQuote>(`${audioPath(id, episode)}/effects/estimate`, undefined, "POST", payload),
  generateEffect: (id: string, episode: string, payload: EffectRequest, max_credits: number) =>
    request<GeneratedEffect>(`${audioPath(id, episode)}/effects`, undefined, "POST", { ...payload, max_credits }),
  cueTakes: (id: string, episode: string, cue: string, revision: string, signal?: AbortSignal) =>
    request<CueTakes>(`${audioPath(id, episode)}/cues/${encodeURIComponent(cue)}/takes?revision=${revision}`, signal),
  changeTake: (id: string, episode: string, cue: string, revision: string, change: object) =>
    request<CueTakes>(`${audioPath(id, episode)}/cues/${encodeURIComponent(cue)}/takes`, undefined, "POST",
      { revision, ...change }),
  takeUrl: (id: string, take: number) => `/api/v1${projectPath(id)}/takes/${take}`,
  audition: async (id: string, episode: string, revision: string, cue_id: string, take_id?: number) => {
    const response = await send(`${audioPath(id, episode)}/audition`, undefined, "POST", { revision, cue_id, take_id });
    const parts = await response.formData();
    const timeline = JSON.parse(String(parts.get("timeline")));
    const audio = parts.get("audio");
    if (!(audio instanceof Blob)) throw new ApiError("audition_error", "Studio did not return audition audio.");
    return { ...timeline, audio } as Audition;
  },
  reviewSynthesis: (id: string, episode: string, revision: string, line_id: string | undefined, variants: number) =>
    request<Quote>(`${audioPath(id, episode)}/synthesis`, undefined, "POST", { revision, line_id, variants }),
  startSynthesis: (id: string, episode: string, reviewId: string, max_credits: number) =>
    request<SynthesisJob>(`${audioPath(id, episode)}/synthesis/${reviewId}`, undefined, "POST", { max_credits }),
  synthesisStatus: (id: string, episode: string, reviewId: string, signal?: AbortSignal) =>
    request<SynthesisJob>(`${audioPath(id, episode)}/synthesis/${reviewId}`, signal),
  cancelSynthesis: (id: string, episode: string, reviewId: string) =>
    request<SynthesisJob>(`${audioPath(id, episode)}/synthesis/${reviewId}/cancel`, undefined, "POST", {}),
  outstandingSynthesis: (id: string, signal?: AbortSignal) =>
    request<OutstandingSynthesis[]>(`${projectPath(id)}/synthesis/requests`, signal),
  settleSynthesis: (id: string, row: OutstandingSynthesis, confirmed_credits: number) =>
    request<{ confirmed_credits: number; take_id: number | null }>(
      `${projectPath(id)}/synthesis/requests/${row.id}`, undefined, "POST",
      { episode: row.episode, confirmed_credits },
    ),
  renders: (id: string, episode: string, signal?: AbortSignal) => request<RenderJob[]>(renderPath(id, episode), signal),
  startRender: (id: string, episode: string, revision: string, kind: RenderKind, scene_id?: string) =>
    request<RenderJob>(renderPath(id, episode), undefined, "POST", { revision, kind, scene_id }),
  cancelRender: (id: string, episode: string, job: string) =>
    request<RenderJob>(`${renderPath(id, episode)}/${job}/cancel`, undefined, "POST", {}),
  approveMix: (id: string, episode: string, job: string, revision: string, reviewer: string, notes: string) =>
    request<RenderJob>(`${renderPath(id, episode)}/${job}/approve`, undefined, "POST",
      { revision, reviewer, notes, listened: true }),
  exportRelease: (id: string, episode: string, job: string, revision: string) =>
    request<RenderJob>(`${renderPath(id, episode)}/${job}/export`, undefined, "POST", { revision }),
  renderFile: (id: string, episode: string, job: string, name: string, download = false) =>
    `/api/v1${renderPath(id, episode)}/${job}/${download ? "downloads" : "files"}/${encodeURIComponent(name)}`,
};
