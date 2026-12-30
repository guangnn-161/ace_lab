import type { QuantRoute } from "../lib/types";

export const views = {
  overview: ["Command Center", "M3 3h7v8H3z M14 3h7v5h-7z M3 15h7v6H3z M14 12h7v9h-7z"],
  data: ["Data & Catalog", "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6 M4 12a8 3 0 0 0 16 0"],
  alpha: ["AI Missions", "M12 3l2.2 4.8L19 9l-3.6 3.2L16.5 17 12 14.5 7.5 17l1.1-4.8L5 9l4.8-1.2z M4 21h16"],
  master: ["Master Regular", "M3 12h4l3-8 4 16 3-8h4 M12 2v3 M12 19v3"],
  super: ["Master SuperAlphas", "M12 3l2.6 5.3L20 9.1l-4 3.9.9 5.5L12 16l-4.9 2.5.9-5.5-4-3.9 5.4-.8z"],
  simulate: ["Simulate & Rescue", "M3 12h5l3-9 3 18 3-9h4"],
  autopilot: ["Autopilot & Search", "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0 M8 16l2-6 6-2-2 6z"],
  portfolio: ["Portfolio & Ops", "M3 7h18v13H3z M8 7V4h8v3 M3 12h18 M12 11v3"],
  workspace: ["Workspace & Notes", "M3 5h7l2 3h9v12H3z M3 10h18"],
  webtabs: ["WebView Lab", "M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0 M2 12h20 M12 2q-9 10 0 20 9-10 0-20"],
  skills: ["Agents & Skills", "M4 6h6m4 0h6M4 18h10m4 0h2 M10 3h4v6h-4z M14 15h4v6h-4z"],
};
export const groups: [string, QuantRoute[]][] = [
  ["Research OS", ["overview", "data", "alpha"]],
  ["Execute & Evolve", ["master", "super", "portfolio"]],
  ["Workbench", ["workspace", "webtabs"]], ["System", ["skills"]],
];
export function Icon({ route }: { route: QuantRoute | "left" | "right" | "diagnostics" | "search" }) {
  const extra = {
    left: "M3 4h18v16H3z M9 4v16", right: "M3 4h18v16H3z M15 4v16",
    diagnostics: "M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0 M12 11v6 M12 7v.5",
    search: "M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0 M15 15l6 6",
  };
  return <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round" aria-hidden>
    <path d={route in extra ? extra[route as keyof typeof extra] : views[route as QuantRoute][1]} />
  </svg>;
}
type Destination = [QuantRoute, string?];
const aliases: Record<string, Destination> = {
  notes: ["workspace", "notes"], dashboards: ["workspace", "dashboards"],
  gates: ["portfolio", "gates"], studio: ["overview"],
};
const legacy: Record<string, Destination> = {
  "": ["overview"], overview: ["overview"], data: ["data"], catalog: ["data"],
  generate: ["alpha"], templates: ["alpha"], operators: ["alpha"],
  research: ["alpha"], simulate: ["master", "history"], results: ["master", "history"],
  rescue: ["master", "history"], "rescue-tuner": ["master", "history"],
  evolution: ["master", "switch"], evolve: ["master", "switch"], forge: ["master", "switch"],
  experiments: ["alpha"], autopilot: ["alpha"],
  memetic: ["master", "switch"], campaigns: ["master", "quote"],
  master: ["master", "pool"], "master-regular": ["master", "pool"],
  super: ["super", "studio"], "master-super": ["super", "studio"],
  "quality-guards": ["portfolio", "quality"], "ops-center": ["portfolio", "ops"],
  "submission-hub": ["portfolio", "submission"], portfolio: ["portfolio", "rankings"], osmosis: ["portfolio", "ops"],
};
export function destination(target: string, studio = false): Destination {
  if (studio && /^\/(?:[a-z0-9_-]+(?:\/[a-z0-9_-]+)*\/?)?$/i.test(target)) {
    const [, root, part] = target.split("/");
    if (root === "ops-center" && part === "campaigns") return legacy.campaigns;
    if (Object.hasOwn(legacy, root)) return legacy[root];
  } else if (!studio) {
    const key = target.replace(/^\//, "").replace(/^web[-_]tabs$/, "webtabs");
    if (Object.hasOwn(aliases, key)) return aliases[key];
    if (Object.hasOwn(views, key)) return [key as QuantRoute];
  }
  throw new Error("Unknown destination");
}
