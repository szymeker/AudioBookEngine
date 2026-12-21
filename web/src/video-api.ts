import { episodePath, request } from "./api";

export type Orientation = "landscape" | "portrait";
export type Target = "youtube" | "spotify" | "shorts";
export type Anchor = string | { event: string; point: "start" | "end"; offset_ms: number };
export type Span = { from: Anchor | 0; until: Anchor };

export interface Shot {
  id: string;
  at: Anchor | 0;
  image: string;
  description?: string;
  portrait_image?: string;
  portrait_crop?: number[];
  start_crop?: number[];
  end_crop?: number[];
  motion: "hold" | "push_in" | "pan";
}

export interface Clip extends Span {
  id: string;
  targets: Exclude<Target, "youtube">[];
  captions: "burned_in" | "none";
}

export interface Plan {
  schema_version: 1;
  episode: string;
  audio_build_id: string;
  range?: Span;
  shots: Shot[];
  clips: Clip[];
  thumbnail_shot?: string;
}

export interface VideoEvent {
  id: string;
  type: string;
  scene_id: string;
  start_frame: number;
  end_frame: number;
  text: string | null;
}

export interface Storyboard {
  revision: string;
  yaml: string | null;
  plan: Plan | null;
  issue: string | null;
  orientations?: Record<string, Orientation>;
  status?: {
    sample_rate: number;
    shots: { id: string; start_frame: number; end_frame: number }[];
    images: { id: string; selected: string | null; versions: string[] }[];
    gaps: { code: string; detail: string; image: string | null; shot: string | null; clips: string[] }[];
    warnings: string[];
  };
}

export interface Source {
  id: string;
  title: string;
  duration: number;
}

export interface UploadEntry {
  id: string;
  file: string;
  orientation: Orientation;
  source?: string;
  rights?: string;
  rights_scope: "review" | "release";
}

interface Report {
  fps: number;
  orientation: Orientation;
  sample_rate: number;
  audio_start_sample: number;
  warnings: string[];
  shots: { id: string; first_video_frame: number; placeholder: boolean }[];
}

export interface Job {
  id: string;
  kind: "preview" | "build";
  phase: string;
  status: "queued" | "running" | "cancelling" | "completed" | "failed" | "cancelled";
  message: string | null;
  output?: string;
  files?: string[];
  report?: Report & { targets?: Record<string, Report> };
}

export interface Approval {
  rights_issues: string[];
  approval: { reviewer: string; approved_at: string } | null;
  downloads: string[];
}

interface RenderOptions {
  revision: string;
  kind: Job["kind"];
  orientation?: Orientation;
  span?: Span;
  clip?: string;
  targets?: Target[];
}

export interface Brief { id: string; files: string[] }

export function videoApi(project: string, episode: string) {
  const base = `${episodePath(project, episode)}/video`;
  const link = (parts: string[]) => `/api/v1${base}/${parts.map(encodeURIComponent).join("/")}`;
  return {
    link,
    sources: () => request<{ sources: Source[]; rejected: { build_id: string; reason: string }[]; references: Record<string, string> }>(`${base}/sources`),
    events: (source: string, signal?: AbortSignal) =>
      request<{ sample_rate: number; events: VideoEvent[] }>(`${base}/sources/${source}/events`, signal),
    storyboard: () => request<Storyboard>(`${base}/storyboard`),
    save: (revision: string, content: { plan: Plan } | { yaml: string }) =>
      request<Storyboard>(`${base}/storyboard`, undefined, "PUT", { revision, ...content }),
    brief: (revision: string, audio_build_id: string, references: string[]) =>
      request<Brief>(`${base}/brief`, undefined, "POST", { revision, audio_build_id, references }),
    upload: (file: File) => request<{ id: string }>(`${base}/uploads`, undefined, "POST", file),
    import: (revision: string, images: UploadEntry[]) =>
      request<{ results: { image_id: string; outcome: string; detail: string | null }[]; storyboard: Storyboard }>(
        `${base}/images`, undefined, "POST", { revision, images },
      ),
    select: (revision: string, image: string, sha256: string) =>
      request<Storyboard>(`${base}/images/${encodeURIComponent(image)}/selection`, undefined, "PUT", { revision, sha256 }),
    jobs: (signal?: AbortSignal) => request<Job[]>(`${base}/jobs`, signal),
    render: (options: RenderOptions) => request<Job>(`${base}/jobs`, undefined, "POST", options),
    cancel: (id: string) => request<Job>(`${base}/jobs/${id}/cancel`, undefined, "POST", {}),
    approval: (id: string, signal?: AbortSignal) => request<Approval>(`${base}/approvals/${id}`, signal),
    approve: (revision: string, id: string, reviewer: string) =>
      request<Approval>(`${base}/approvals/${id}`, undefined, "POST", { revision, reviewer }),
    release: (revision: string, id: string) =>
      request<Approval>(`${base}/releases/${id}`, undefined, "POST", { revision }),
  };
}

export type VideoApi = ReturnType<typeof videoApi>;
