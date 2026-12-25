// hub 的 JSON 接口。前后端分离部署时看板和 hub 由 nginx 反代到同一个源，所以路径仍是
// 站内绝对路径、Cookie 仍是 same-origin —— 不需要 CORS，也没有 baseURL 这一说。
// 鉴权靠 Cookie（login() 拿令牌换来的），这里只负责在 401 时把「需要令牌」抛给页面。

export class ApiError extends Error {
  status: number;
  body: any;
  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

export async function request<T>(path: string, init?: { method?: string; body?: unknown; signal?: AbortSignal }): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (init?.body !== undefined && !(init.body instanceof Blob)) headers["Content-Type"] = "application/json";
  const resp = await fetch(path, {
    method: init?.method || "GET",
    credentials: "same-origin",
    signal: init?.signal,
    headers,
    body: init?.body instanceof Blob ? init.body : JSON.stringify(init?.body),
  });
  let body: any = null;
  try {
    body = await resp.json();
  } catch {
    /* 非 JSON 响应，下面按状态码处理 */
  }
  if (!resp.ok) {
    throw new ApiError(resp.status, (body && (body.error || body.log)) || `HTTP ${resp.status}`, body);
  }
  return body as T;
}

/** 采集类命令的返回：非 2xx 时 hub 也会把这次执行的日志放在 log 里，409 是「业务上失败」不是坏请求。 */
export interface CommandResult {
  ok: boolean;
  service: string;
  log: string;
  latest?: Brief | null;
}

async function command(path: string): Promise<CommandResult> {
  try {
    return await request<CommandResult>(path, { method: "POST" });
  } catch (err) {
    if (err instanceof ApiError && err.status === 409 && err.body && typeof err.body.log === "string") {
      return err.body as CommandResult;
    }
    throw err;
  }
}

export interface Incremental {
  covered: number;
  total: number;
  pct: number | null;
}

export interface Brief {
  at: string;
  version: string | null;
  instruction: number;
  branch: number;
  covered: number;
  total: number;
  classesHit: number;
  classesTotal: number;
  line?: number;
  linesCovered?: number;
  linesTotal?: number;
  incremental: Incremental | null;
  kind?: string;
}

export interface ServiceRow {
  name: string;
  project: string | null;
  channel: "pull" | "push";
  endpoint: string;
  version: string | null;
  online: boolean | null;
  unknown: boolean;
  onlineAt: string | null;
  instances: number | null;
  ageSeconds: number | null;
  stale: boolean;
  pushMixed: boolean;
  runtime: Brief | null;
  unit: Brief | null;
  diff: { version: string; base: string; addedLines: number; files: number; at: string; origin: "upload" | "sources" } | null;
  breaks: number;
  hasReport: boolean;
}

export interface Counts {
  services: number;
  online: number;
  offline: number;
  unknown: number;
  stale: number;
  attention: number;
}

export interface Overview {
  generatedAt: string;
  staleAfterSeconds: number;
  projects: { name: string; title: string | null; description: string | null; services: ServiceRow[]; counts: Counts }[];
  unassigned: ServiceRow[];
  counts: Counts;
}

export interface IncFile {
  path: string;
  covered: number;
  total: number;
  pct: number | null;
  missed: number[];
  group: string | null;
}

export interface IncView {
  covered: number;
  total: number;
  pct: number | null;
  version: string | null;
  files: IncFile[];
  unmatched: string[];
  ambiguous: { file: string; paths: string[] }[];
  skipped: number;
}

export interface SourceLine {
  nr: number | null;
  text: string | null;
  status: "covered" | "missed" | "nocode" | "context" | "gap";
}

export interface SourceView {
  path: string;
  reportFile: string;
  sourceFound: boolean;
  sourcePath: string | null;
  /** 取的是哪一版的源码（incremental.json 里记的版本） */
  sourceVersion: string | null;
  /** 该版本传过源码时才有全文；只有片段时为 false */
  fullAvailable: boolean;
  full: boolean;
  totalLines: number | null;
  covered: number;
  total: number;
  added: number;
  lines: SourceLine[];
  reportUrl: string | null;
}

export interface VersionRow extends Brief {
  dir: string;
  sealedAt: string;
  sealedBy: string;
  matchRate: number | null;
  reportUrl: string;
  xmlUrl: string;
}

export interface BreakRow {
  at: string;
  from?: string;
  to?: string;
  sealedAs?: string;
  reason?: string;
  instances?: number;
}

export type StatusFields = Omit<ServiceRow, "runtime" | "unit">;

export interface ArchiveRef {
  version: string;
  dir: string;
  sealedAt: string;
  sealedBy: string;
  at: string;
}

/** detail?version= 时带回来的那个归档：结算快照 + 归档元数据 */
export interface ViewingVersion extends ArchiveRef {
  execCount: number | null;
  healthVerdict: string | null;
  matchRate?: number | null;
  kind: string;
}

export interface Detail extends StatusFields {
  viewingVersion: ViewingVersion | null;
  config: Record<string, unknown>;
  runtime: {
    latest: Brief | null;
    history: Brief[];
    versions: VersionRow[];
    archives: ArchiveRef[];
    breaks: BreakRow[];
    instances: { peer: string; since: string; last: string | null }[];
    incremental: IncView | null;
    /** 这一版的源码是否已同步（sync-sources） */
    sourcesUploaded: boolean;
    reportUrl: string | null;
    xmlUrl: string;
  };
  unit: {
    latest: Brief | null;
    history: Brief[];
    incremental: IncView | null;
    xmlUrl: string | null;
  };
}

/** /api/services/{name}/trend：某天或某个日期区间内的快照 */
export interface Trend {
  from: string;
  to: string;
  /** 区间内的快照总数；点多了服务端会均匀抽稀，points 少于它时 sampled 为 true */
  count: number;
  sampled: boolean;
  points: Brief[];
}

export interface Project {
  id: number;
  name: string;
  title: string | null;
  description: string | null;
  services: string[];
}

export interface ReportVersion extends Brief {
  dir: string;
  sealedAt: string;
  matchRate: number | null;
  reportUrl: string;
  xmlUrl: string;
}

export interface ReportService {
  name: string;
  channel: "pull" | "push";
  version: string | null;
  online: boolean | null;
  unknown: boolean;
  stale: boolean;
  breaks: number;
  ageSeconds: number | null;
  runtime: Brief | null;
  unit: Brief | null;
  versions: ReportVersion[];
  unitReports: Brief[];
}

export interface CompareSide {
  ref: string;
  label: string;
  version: string | null;
  dir: string | null;
  at: string | null;
  sealedAt: string | null;
  summary: Brief | null;
  hasReport: boolean;
}

export interface CompareFileSide {
  covered: number;
  total: number;
  pct: number | null;
  linesCovered: number;
  linesTotal: number;
}

export interface CompareFile {
  path: string;
  a: CompareFileSide | null;
  b: CompareFileSide | null;
  status: "changed" | "same" | "added" | "removed";
  delta: number | null;
}

export interface Compare {
  service: string;
  a: CompareSide;
  b: CompareSide;
  delta: { instruction: number | null; branch: number | null; covered: number | null; total: number | null;
           classesHit: number | null; classesTotal: number | null; incremental: number | null };
  files: CompareFile[];
  counts: { changed: number; same: number; added: number; removed: number };
}

export interface ProjectReport {
  project: string;
  title: string;
  days: number;
  /** 按日期区间查时是规整后的日期；按 days 查时为 null */
  from: string | null;
  to: string | null;
  since: string | null;
  until: string | null;
  generatedAt: string;
  services: ReportService[];
  counts: Counts;
}

const enc = encodeURIComponent;

export const api = {
  overview: () => request<Overview>("/api/overview"),
  detail: (name: string, version?: string | null) =>
    request<Detail>(`/api/services/${enc(name)}/detail${version ? `?version=${enc(version)}` : ""}`),
  health: () => request<{ ok: boolean; version: string }>("/api/health"),
  source: (name: string, kind: "runtime" | "unit", file: string, version?: string | null, full = false) =>
    request<SourceView>(`/api/services/${enc(name)}/source?kind=${kind}&file=${enc(file)}${version ? `&version=${enc(version)}` : ""}${full ? "&full=1" : ""}`),
  /** 手动触发：拉一次快照并出报告（累加，不清零） */
  dump: (name: string) => command(`/api/dump?service=${enc(name)}`),
  /** 手动触发：结算当前周期并归档（dump --reset + 归档 + 终版报告） */
  predeploy: (name: string, version?: string) =>
    command(`/api/predeploy?service=${enc(name)}${version ? `&version=${enc(version)}` : ""}`),
  /** 手动触发：用已有 exec 重出报告 */
  report: (name: string) => command(`/api/report?service=${enc(name)}`),
  /** 趋势图：from / to 是 YYYY-MM-DD（含两端），都不给是今天 */
  trend: (name: string, from: string, to: string) =>
    request<Trend>(`/api/services/${enc(name)}/trend?from=${enc(from)}&to=${enc(to)}`),
  compare: (name: string, a: string, b: string) =>
    request<Compare>(`/api/services/${enc(name)}/compare?a=${enc(a)}&b=${enc(b)}`),
  /** 时间范围二选一：range（YYYY-MM-DD 两端都含）优先，否则 days（0 不限） */
  projectReport: (name: string, days: number, range?: [string, string] | null) =>
    request<ProjectReport>(`/api/projects/${enc(name)}/report?${range ? `from=${enc(range[0])}&to=${enc(range[1])}` : `days=${days}`}`),
  projects: () => request<{ projects: Project[] }>("/api/projects"),
  createProject: (body: { name: string; title?: string | null; description?: string | null }) =>
    request<{ project: Project }>("/api/projects", { method: "POST", body }),
  updateProject: (name: string, body: { title?: string | null; description?: string | null }) =>
    request<{ project: Project }>(`/api/projects/${enc(name)}`, { method: "PATCH", body }),
  deleteProject: (name: string) => request<{ ok: boolean }>(`/api/projects/${enc(name)}`, { method: "DELETE" }),
  /** 把服务归到某个项目；project 传 null 表示解绑 */
  assignService: (service: string, project: string | null) =>
    request<{ service: unknown }>(`/api/services/${enc(service)}`, { method: "PATCH", body: { project } }),
};

/** 用令牌换 Cookie。换到了就地刷新，当前 hash 深链会保留。
 *
 * 不再走「跳 /?token= 让 hub 种 Cookie」那条老路：分离部署时首页是 nginx 发的，
 * hub 压根收不到那个请求。令牌只出现在这一个请求的头里，不进地址栏和浏览器历史。
 */
export async function login(token: string): Promise<void> {
  const resp = await fetch("/api/login", {
    method: "POST",
    credentials: "same-origin",
    headers: { "X-Covhub-Token": token, Accept: "application/json" },
  });
  if (!resp.ok) throw new ApiError(resp.status, resp.status === 401 ? "令牌不对" : `HTTP ${resp.status}`);
  window.location.reload();
}
