import { realpathSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { extname, isAbsolute, join, relative, sep } from "node:path";
import { partition } from "./webviews";

export function resolveAceFilePath(workspacePath: string, relativePath: string) {
  const parts = decodeURIComponent(relativePath).split(/[\\/]/);
  if (parts.some(part => !part || /[:\0]|[. ]$/.test(part))) {
    throw new Error("Unsafe report path");
  }
  const root = realpathSync(workspacePath);
  const file = realpathSync(join(root, ...parts));
  const inside = relative(root, file);
  if (!inside || inside === ".." || inside.startsWith(".." + sep) || isAbsolute(inside)) {
    throw new Error("Report escapes project");
  }
  return file;
}

const mime: Record<string, string> = {
  ".html": "text/html", ".htm": "text/html", ".css": "text/css",
  ".js": "application/javascript", ".mjs": "application/javascript", ".json": "application/json",
  ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
  ".pdf": "application/pdf", ".md": "text/markdown", ".txt": "text/plain",
};

export function getMimeType(filePath: string) {
  return mime[extname(filePath).toLowerCase()] ?? "application/octet-stream";
}

export function registerAceFileProtocol(apiBaseUrl: string) {
  // Load Electron only in the main process. Protocol handlers are session-specific.
  const { session } = require("electron") as typeof import("electron");
  const base = new URL(apiBaseUrl);
  if (base.origin !== "http://127.0.0.1:8788") throw new Error("Expected ACE Lab loopback URL");
  session.fromPartition(partition).protocol.handle("acefile", async request => {
    try {
      const url = new URL(request.url);
      if (!/^[a-z0-9_-]+$/i.test(url.host) || url.username || url.password || request.method !== "GET")
        return new Response(null, { status: 400 });
      const project = await fetch(new URL("/api/v1/projects/" + url.host, base), {
        redirect: "error", signal: AbortSignal.timeout(5000),
      });
      if (!project.ok) return new Response(null, { status: 404 });
      const { workspace_path } = await project.json();
      const file = resolveAceFilePath(workspace_path, url.pathname.slice(1));
      return new Response(new Uint8Array(await readFile(file)), {
        headers: {
          "Content-Type": getMimeType(file),
          "X-Content-Type-Options": "nosniff",
          "Cache-Control": "no-store",
          "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
          "Cross-Origin-Resource-Policy": "same-origin",
        },
      });
    } catch {
      return new Response(null, { status: 404 });
    }
  });
}
