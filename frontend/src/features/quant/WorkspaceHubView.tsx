import type { ComponentProps } from "react";
import { ProjectsPanel } from "../projects/ProjectsPanel";
import { DashboardView } from "../dashboards/DashboardView";
import { Sections, type SectionProps } from "./shared";

type Props = Omit<ComponentProps<typeof ProjectsPanel>, "notesOnly"> & SectionProps & {
  slug: string | null; chooseDashboard: (slug: string | null) => void; open: (url: string) => void;
};

export function WorkspaceHubView({ section, choose, slug, chooseDashboard, open, ...props }: Props) {
  return <div className="stack">
    <Sections section={section} choose={choose}
      tabs={{ projects: "Projects", notes: "Notes & Snapshots", dashboards: "Dashboards & Watches" }} />
    {!props.pid && section && section !== "projects" ? <p>Select or create a project first.</p>
      : section === "dashboards" ? <DashboardView pid={props.pid} revision={props.revision}
        slug={slug} choose={chooseDashboard} open={open} />
      : <ProjectsPanel {...props} notesOnly={section === "notes"} />}
  </div>;
}
