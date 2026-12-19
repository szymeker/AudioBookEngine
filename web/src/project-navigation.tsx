export type ProjectPage = "overview" | "assets" | "cast";

export function ProjectNavigation({ project, current }: { project: string; current?: ProjectPage }) {
  const root = `#project/${project}`;
  return (
    <nav className="project-nav" aria-label="Project pages">
      <a href={root} aria-current={current === "overview" ? "page" : undefined}>Overview</a>
      <a href={`${root}/browse/assets`} aria-current={current === "assets" ? "page" : undefined}>Assets</a>
      <a href={`${root}/browse/cast`} aria-current={current === "cast" ? "page" : undefined}>Cast</a>
    </nav>
  );
}
