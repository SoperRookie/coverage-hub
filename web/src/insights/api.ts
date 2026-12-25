import { request } from "../api";

export interface Engine {
  id: string;
  label: string;
  kind: string;
  model: string;
  runnerId: string | null;
  available: boolean;
  reason: string;
}
export interface Job {
  peers?: Record<string,string>;
  id: string;
  kind: "scan" | "generate";
  head: string;
  base: string | null;
  archive?: string | null;
  createdAt: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  error: string | null;
  engine: string | null;
  scanId: string | null;
  pathId?: string;
  apiIds?: string[];
  changeIds?: string[];
}
export interface Workspace {
  gitSource?: {state:"unbound"|"bound"|"invalid"; subdir?:string};
  peers?: Record<string, Workspace["versions"]>;
  enabled: boolean;
  versions: { version: string; files: number; uploadedAt: string; commit?: string }[];
  engines: Engine[];
  jobs: Job[];
}
export interface Api {
  service?: string;
  id: string;
  method: string;
  url: string;
  handler: string;
  title: string;
  paths: { id: string; nodes: string[]; condition: string; truncated: boolean; uncertain: boolean }[];
  changeIds: string[];
}
export interface CallNode {
  service?: string;
  remote?: { host: string; method: string; url: string }[];
  targets?: { id: string; service: string; route: string }[];
  id: string;
  label: string;
  kind: string;
  file: string | null;
  start: number;
  end: number;
}
export interface Line {
  nr: number;
  text: string;
  runtime: string;
  unit: string;
}
export interface Change {
  service?: string;
  id: string;
  file: string;
  lines: number[];
  baseLines: number[];
  kind: "added" | "modified" | "deleted" | "moved";
  nodeId: string | null;
  apiIds: string[];
  possibleApiIds: string[];
  baseApiIds?: string[];
  reason: string;
  code: Line[];
}
export interface Scan {
  services?: Record<string,string>;
  primary?: string;
  apis: Api[];
  nodes: Record<string, CallNode>;
  changes: Change[];
  warnings: string[];
  stats: { resolved: number; calls: number };
  baseApis?: Api[];
  baseNodes?: Record<string, CallNode>;
  digest: string;
  stale: boolean;
}
export interface Point {
  id: string;
  apiId: string;
  changeId: string;
  pathId: string;
  engine: string;
  priority: string;
  category: string;
  title: string;
  precondition: string;
  steps: string[];
  expected: string[];
  needsConfirmation: string[];
  lines: number[];
  status: "pending" | "accepted" | "rejected";
  comment: string;
  revision: number;
}
export interface Result {
  job: Job;
  result: Scan | null;
  points: Point[];
}
export interface Source { file: string; lines: Line[]; truncated: boolean }
export type Review = Pick<Point, "status" | "revision" | "title" | "steps" | "expected" | "comment">;
export type Selection = { pathId?: string; apiIds: string[]; changeIds: string[] };
export const active = (job: Job) => job.status === "running" || job.status === "queued";
export const jobStates = { queued: "排队中", running: "执行中", done: "已完成", failed: "失败", cancelled: "已取消" };
export const kinds = { added: "新增", modified: "修改", deleted: "删除", moved: "移动" };

export function insights(service: string, signal: AbortSignal) {
  const root = "/api/insights/" + encodeURIComponent(service);
  const jobUrl = (id: string) => root + "/jobs/" + encodeURIComponent(id);
  const submit = (url: string, body?: unknown) => request<{ job: Job }>(url, { method: "POST", body, signal });
  return {
    workspace: () => request<Workspace>(root + "/workspace", { signal }),
    scan: (head: string, base: string | null, archive: string | null, peers: Record<string,string> = {}) => submit(root + "/scans", { head, base, archive, peers }),
    generate: (scanId: string, engine: string, selection: Selection) =>
      submit(root + "/generate", { scanId, engine, ...selection }),
    cancel: (id: string) => submit(jobUrl(id) + "/cancel"),
    result: (id: string, signalOverride?: AbortSignal) => request<Result>(jobUrl(id), { signal: signalOverride || signal }),
    source: (id: string, node: string, base: boolean, signal: AbortSignal) =>
      request<Source>(jobUrl(id) + "/source?" + new URLSearchParams({ node, base: String(base) }), { signal }),
    review: (id: string, body: Review) => request<{ point: Point }>(root + "/points/" + encodeURIComponent(id) + "/review",
      { method: "POST", body, signal }),
    exportUrl: (id: string, format: string) => jobUrl(id) + "/export?format=" + format,
  };
}
export type Client = ReturnType<typeof insights>;
