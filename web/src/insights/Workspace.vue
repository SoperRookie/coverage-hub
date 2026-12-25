<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import "element-plus/es/components/message/style/css";
import "element-plus/es/components/message-box/style/css";
import type { ServiceRow } from "../api";
import PageHeader from "../components/PageHeader.vue";
import { when } from "../ui/colors";
import { active, insights, jobStates, type Job, type Result, type Selection, type Workspace } from "./api";
import Explore from "./Explore.vue";
import ReviewCases from "./ReviewCases.vue";
import JenkinsSource from "./JenkinsSource.vue";

const props = defineProps<{
  project: { name: string; label: string; services: ServiceRow[] };
  service: ServiceRow;
  tab?: string;
  onError: (err: unknown) => boolean;
}>();
const router = useRouter();
const route = useRoute();
const lifetime = new AbortController();
const client = insights(props.service.name, lifetime.signal);
const data = shallowRef<Workspace>();
const result = shallowRef<Result>();
const selectedEngine = ref("rules");
const loading = ref(false);
const loadingResult = ref(false);
const busy = ref(false);
const jenkinsOpen = ref(false);
const enginesOpen = ref(false);
const tabs = { apis: "API 全景", impact: "新增影响", cases: "测试点与用例", jobs: "任务与历史" };
const query = (key: string) => typeof route.query[key] === "string" ? route.query[key] : "";
const versions = computed(() => data.value?.versions || []);
const hasVersion = (name?: string | null) => versions.value.some(v => v.version === name);
const head = computed(() => query("head") || (hasVersion(props.service.version) && props.service.version) || versions.value[0]?.version || "");
function suggestedBase(target: string) {
  const d = props.service.diff;
  if (d?.origin === "sources" && d.version === target && d.base !== target && hasVersion(d.base)) return d.base;
  const index = versions.value.findIndex(v => v.version === target);
  return index < 0 ? "" : versions.value[index + 1]?.version || "";
}
const base = computed(() => "base" in route.query ? query("base") : suggestedBase(head.value));
const archive = computed(() => query("archive"));
const tab = computed(() => props.tab || (base.value ? "impact" : "apis"));
const peerOptions = computed(() => Object.entries(data.value?.peers || {}));
const peers = computed<Record<string,string>>(() => {
  try {
    const value = JSON.parse(query("peers") || "{}");
    if (value && typeof value === "object" && !Array.isArray(value) &&
        Object.values(value).every(v=>typeof v==="string")) return value;
  } catch { /* 失效的分享链接，回到单服务范围 */ }
  return {};
});
function scopeKey(scope: Record<string,string> = {}) {
  return JSON.stringify(Object.entries(scope).sort(([a],[b])=>a.localeCompare(b)));
}
function choosePeers(scope:Record<string,string>) {
  navigate(tab.value, {peers:Object.keys(scope).length ? JSON.stringify(scope):undefined, run:undefined,
    generation:undefined, api:undefined, path:undefined, change:undefined});
}
function setPeer(name:string, version:string) {
  const selected = {...peers.value};
  if (version) selected[name] = version;
  else delete selected[name];
  choosePeers(selected);
}
function selectAll() {
  choosePeers(Object.fromEntries(peerOptions.value.flatMap(([name,rows])=> {
    const current = props.project.services.find(s=>s.name===name)?.version;
    const row = rows.find(v => v.version===current) || rows[0];
    return row ? [[name,row.version]] : [];
  })));
}
const scopeReady = computed(()=>Object.entries(peers.value).every(([name,version])=>
  data.value?.peers?.[name]?.some(v=>v.version===version)));
const valid = computed(() => scopeReady.value && hasVersion(head.value) && (!base.value || hasVersion(base.value)) && base.value !== head.value);
const jobs = computed(() => data.value?.jobs || []);
const matching = computed(() => jobs.value.filter(j =>
  j.kind === "scan" && scopeKey(j.peers) === scopeKey(peers.value) && j.head === head.value && (j.base || "") === base.value && (j.archive || "") === archive.value));
const scanJob = computed(() => query("run") ? matching.value.find(j => j.id === query("run"))
  : matching.value.find(j => j.status === "done") || matching.value[0]);
const generation = computed(() => jobs.value.find(j => j.id === query("generation") && j.scanId === scanJob.value?.id));
const scan = computed(() => result.value?.job.id === scanJob.value?.id ? result.value?.result : null);
const engine = computed(() => data.value?.engines.find(e => e.id === selectedEngine.value));
const engineName = (id: string | null) => data.value?.engines.find(e => e.id === id)?.label || id;
const filterHistory = ref(false);
const history = computed(() => filterHistory.value ? jobs.value.filter(j => j.head === head.value) : jobs.value);
let timer: number | undefined;
let loadSeq = 0;
let read: AbortController | undefined;

function report(err: unknown) {
  if (!lifetime.signal.aborted && !(err instanceof DOMException && err.name === "AbortError")) props.onError(err);
}
async function refresh(manual = false) {
  const seq = ++loadSeq;
  window.clearTimeout(timer);
  loading.value = true;
  try {
    const workspace = await client.workspace();
    if (seq !== loadSeq || lifetime.signal.aborted) return;
    data.value = workspace;
    if (manual) await loadResult();
    if (workspace.jobs.some(active)) timer = window.setTimeout(refresh, 2000);
  } catch (err) { report(err); }
  finally { if (seq === loadSeq) loading.value = false; }
}
async function loadResult() {
  const job = scanJob.value;
  read?.abort();
  loadingResult.value = false;
  if (result.value?.job.id !== job?.id) result.value = undefined;
  if (job?.status !== "done") return;
  const controller = read = new AbortController();
  loadingResult.value = true;
  try {
    const response = await client.result(job.id, controller.signal);
    if (!controller.signal.aborted) result.value = response;
  } catch (err) { report(err); }
  finally { if (!controller.signal.aborted) loadingResult.value = false; }
}
// 轮询仅更新任务摘要，选中扫描或完成生成后才取完整调用图。
watch(() => [scanJob.value?.id, scanJob.value?.status,
  jobs.value.filter(j => j.scanId === scanJob.value?.id && j.status === "done").map(j => j.id).join()].join("|"), loadResult);
onMounted(refresh);
onBeforeUnmount(() => { lifetime.abort(); read?.abort(); window.clearTimeout(timer); });

function navigate(next: string, extra: Record<string, string | undefined> = {}) {
  return router.replace({ name: "insights", params: { project: props.project.name, tab: next },
    query: { service: props.service.name, head: head.value || undefined, base: base.value,
      archive: archive.value || undefined, peers: query("peers") || undefined, run: query("run") || undefined, ...extra } });
}
function serviceChanged(name: string) {
  router.push({ name: "insights", params: { project: props.project.name, tab: "" }, query: { service: name } });
}
function targetChanged(target: string) {
  const from = suggestedBase(target);
  navigate(from ? "impact" : "apis", { head: target, base: from, archive: undefined, run: undefined });
}
function baseChanged(from: string) {
  navigate(from ? "impact" : "apis", { base: from || "", run: undefined });
}
function openJob(j: Job, file?: string) {
  const isScan = j.kind === "scan";
  return navigate(isScan ? (j.base ? "impact" : "apis") : "cases", {
    head: j.head, base: j.base || "", peers:j.peers ? JSON.stringify(j.peers) : undefined, archive: j.archive || undefined,
    run: (isScan ? j.id : j.scanId) || undefined, generation: isScan ? undefined : j.id, file,
  });
}
async function submit(action: () => Promise<{ job: Job }>, file?: string) {
  if (busy.value || lifetime.signal.aborted) return;
  busy.value = true;
  const original = route.fullPath;
  try {
    const { job } = await action();
    if (lifetime.signal.aborted) return;
    if (route.fullPath === original) await openJob(job, file);
    await refresh();
  } catch (err) { report(err); }
  finally { busy.value = false; }
}
function startScan() {
  submit(() => client.scan(head.value, base.value || null, archive.value || null, peers.value), query("file") || undefined);
}
async function generate(selection: Selection, scanId = scanJob.value?.id, id = selectedEngine.value) {
  if (!scanId) return;
  const e = data.value?.engines.find(e => e.id === id);
  if (!e?.available) return ElMessage.warning(e?.reason || "引擎不可用，请检查服务端配置。");
  if (id !== "rules") {
    const target = e.runnerId ? "本地执行器 " + e.runnerId + "。智能体可能调用云端模型" : "模型服务 " + e.model;
    try {
      const scope = Object.keys(scan.value?.services || {}).join("、") || props.service.name;
      await ElMessageBox.confirm("将向" + target + " 发送所选 API、调用路径和变更代码片段。涉及服务有 " + scope + "。请确认这些内容允许发送。", "使用 " + e.label,
        { confirmButtonText: "确认生成", cancelButtonText: "取消" });
    } catch { return; }
  }
  submit(() => client.generate(scanId, id, selection));
}
function retry(j: Job) {
  if (j.kind === "scan") submit(() => client.scan(j.head, j.base, j.archive || null, j.peers));
  else if (j.scanId && j.engine && j.apiIds && j.changeIds)
    generate({ apiIds: j.apiIds, changeIds: j.changeIds, pathId: j.pathId }, j.scanId, j.engine);
}
async function cancel(j: Job) {
  busy.value = true;
  try { await client.cancel(j.id); await refresh(); }
  catch (err) { report(err); }
  finally { busy.value = false; }
}
</script>

<template>
  <PageHeader title="测试洞察" :crumbs="[{ label: 'TestInsight', to: '/insights' }, { label: project.label }]">
    <template #meta>
      <router-link :to="{ path: '/services/' + encodeURIComponent(service.name), query: { v: archive || undefined, tab: 'inc' } }">{{ service.name }} · 新增代码 ↗</router-link>
      <span v-if="archive">运行时归档 {{ archive }}</span>
      <span v-if="scan">扫描于 {{ when(scanJob?.createdAt) }}</span>
    </template>
    <template #actions>
      <el-button :loading="loading" @click="refresh(true)">刷新</el-button>
      <el-button v-if="data?.enabled" @click="jenkinsOpen = true">Jenkins 源码同步</el-button>
      <el-button v-if="data?.enabled" plain type="primary" @click="enginesOpen = true">分析引擎 · {{ engine?.label || '选择' }}</el-button>
    </template>
  </PageHeader>

  <div class="card ti-scope">
    <label>变更服务
      <el-select :model-value="service.name" filterable @change="serviceChanged">
        <el-option v-for="s in project.services" :key="s.name" :value="s.name" />
      </el-select>
    </label>
    <label>基线版本
      <el-select :model-value="base || undefined" placeholder="无基线 · 仅扫描 API" clearable filterable @change="baseChanged">
        <el-option v-for="v in versions" :key="v.version" :value="v.version" :disabled="v.version === head">
          {{ v.version }} <span class="muted">· {{ v.files }} 个文件 {{ v.commit ? "· "+v.commit.slice(0,10) : "" }}</span>
        </el-option>
      </el-select>
    </label>
    <label>目标版本
      <el-select :model-value="head || undefined" placeholder="请选择源码版本" filterable @change="targetChanged">
        <el-option v-for="v in versions" :key="v.version" :value="v.version">
          {{ v.version }} <span class="muted">· {{ v.files }} 个文件 {{ v.commit ? "· "+v.commit.slice(0,10) : "" }}</span>
        </el-option>
      </el-select>
    </label>
    <el-button type="primary" :disabled="!data?.enabled || !valid || matching.some(active)" :loading="busy || matching.some(active)" @click="startScan">
      {{ matching.some(active) ? '扫描中' : scan ? '重新扫描' : '开始扫描' }}
    </el-button>
  </div>

  <details v-if="(peerOptions.length || Object.keys(peers).length) && data?.enabled" class="card ti-peers" :open="!!Object.keys(peers).length && !scopeReady">
    <summary>项目调用链 · {{ 1+Object.keys(peers).length }} / {{ peerOptions.length+1 }} 个服务
      <span v-if="!Object.keys(peers).length">选择同项目服务和源码版本</span>
      <span v-else>{{ Object.entries(peers).map(([name,v])=>name+' @ '+v).join('　') }}</span>
    </summary>
    <div class="ti-row">
      <el-button size="small" @click="selectAll">选中全部有源码的服务</el-button>
      <el-button size="small" @click="choosePeers({})">仅当前服务</el-button>
      <span>对比 {{ service.name }} 的两版代码，其余服务使用选定版本。</span>
    </div>
    <div class="ti-peer-list">
      <label v-for="[name,rows] in peerOptions" :key="name">{{ name }}
        <el-select :model-value="peers[name]" :disabled="!rows.length" filterable clearable
                   :placeholder="rows.length?'选择源码版本':'缺少源码'" @change="setPeer(name,$event)">
          <el-option v-for="v in rows" :key="v.version" :value="v.version" :label="v.version"/>
        </el-select>
      </label>
    </div>
    <p v-if="!scopeReady" class="notice">关联服务版本不可用，请重新选择或切换为仅当前服务。</p>
  </details>
  <nav class="ti-tabs" aria-label="测试洞察">
    <button v-if="project.name!=='__unassigned'" type="button"
            @click="$router.push({name:'insights',params:{project:project.name,tab:'graph'},query:{focus:service.name}})">服务调用图</button>
    <button v-for="(name, key) in tabs" :key="key" type="button" :class="{ current: tab === key }"
            :aria-current="tab === key ? 'page' : undefined" @click="navigate(key)">
      {{ name }} <small v-if="key === 'cases' && result?.points.length">{{ result.points.length }}</small>
      <small v-if="key === 'jobs' && jobs.some(active)">{{ jobs.filter(active).length }} 进行中</small>
    </button>
  </nav>
  <div v-if="!data" class="card empty">{{ loading ? "正在读取源码版本与任务…" : "加载失败，请点击刷新重试。" }}</div>
  <div v-else-if="!data.enabled" class="card empty"><b>测试洞察未启用</b>请到 <router-link to="/settings?tab=general">系统设置 → 平台选项</router-link> 开启测试洞察。</div>
  <template v-else>
    <div v-if="scan?.stale" class="notice">源码已更新。当前展示的是历史分析，生成新测试点前请重新扫描。</div>
    <div v-if="tab === 'jobs'" class="card">
      <div class="card-head">
        <h2>分析记录</h2><span class="hint">{{ history.length }} 个任务</span>
        <span class="spacer"></span>
        <el-checkbox v-if="head" v-model="filterHistory">只看目标版本 {{ head }}</el-checkbox>
      </div>
      <div v-if="!history.length" class="empty">暂无任务。选择源码版本并开始扫描，进度和结果会显示在这里。</div>
      <article v-for="j in history" :key="j.id" class="ti-job">
        <div>
          <strong>{{ j.kind === 'scan' ? '静态扫描' : '生成测试点 · ' + engineName(j.engine) }}</strong>
          <div class="muted">{{ when(j.createdAt) }} · {{ j.id.slice(0,8) }}</div>
        </div>
        <div class="mono">{{ j.base ? j.base + ' → ' : '' }}{{ j.head }}{{ Object.keys(j.peers||{}).length ? ' · 跨服务 × '+(1+Object.keys(j.peers||{}).length) : '' }}{{ j.archive ? ' · 归档 ' + j.archive : '' }}</div>
        <el-tag :type="j.status === 'failed' ? 'danger' : active(j) ? 'primary' : 'info'">{{ jobStates[j.status] }}</el-tag>
        <el-button v-if="active(j)" size="small" :disabled="busy" @click="cancel(j)">取消</el-button>
        <el-button v-else-if="j.status === 'done'" size="small" @click="openJob(j)">查看结果</el-button>
        <el-button v-else size="small" :disabled="busy" @click="retry(j)">重试</el-button>
        <div v-if="j.error" class="notice">{{ j.error }}</div>
      </article>
    </div>
    <template v-else>
      <div v-if="generation" class="notice" :class="{ info: generation.status === 'done' || active(generation) }">
        {{ engineName(generation.engine) }} · 测试点生成{{ jobStates[generation.status] }} {{ generation.error }}
        <el-button v-if="active(generation)" size="small" :disabled="busy" @click="cancel(generation)">取消任务</el-button>
        <el-button v-else-if="generation.status !== 'done'" size="small" :disabled="busy" @click="retry(generation)">重试</el-button>
      </div>
      <div v-if="query('run') && !scanJob" class="card empty"><b>找不到对应的扫描记录</b>请在任务与历史中检查服务与版本，或重新扫描。</div>
      <div v-else-if="scanJob && scanJob.status !== 'done'" class="card empty">
        <b>静态扫描{{ jobStates[scanJob.status] }}</b>
        <p>{{ scanJob.error || (active(scanJob) ? '任务完成后自动展示结果，也可稍后从任务与历史查看。' : '') }}</p>
        <el-button v-if="active(scanJob)" :disabled="busy" @click="cancel(scanJob)">取消任务</el-button>
      </div>
      <div v-else-if="!scan && loadingResult" class="card empty">正在读取调用路径…</div>
      <div v-else-if="!scan && !versions.length" class="card empty">
        <b>{{ data.gitSource?.state==="bound" ? "等待 Jenkins 构建通知" : "请先在 Hub 绑定服务仓库" }}</b>
        <p>构建完成后，Hub 按构建提交拉取源码。同步一个版本可查看 API 路径，两个版本可分析变更影响。</p>
        <el-button type="primary" @click="jenkinsOpen = true">查看 Jenkins 接入步骤</el-button>
      </div>
      <div v-else-if="!scan && !valid" class="notice">该版本组合的源码不可用，请检查 Jenkins 同步结果，或重新选择基线与目标版本。</div>
      <div v-else-if="!base && tab !== 'apis'" class="card empty">
        <b>需要两个源码版本</b>请先选择基线版本并扫描。单个版本可查看
        <el-button link type="primary" @click="navigate('apis')">API 全景 →</el-button>
      </div>
      <div v-else-if="!scan || !scanJob || !result" class="card empty">
        <b>{{ scanJob ? '读取扫描结果失败，请刷新重试' : '尚未扫描此版本组合' }}</b>
        {{ base ? '对比基线和目标版本，查看变更行涉及的 API 及其调用路径。' : '扫描目标版本，查看全部已识别的 API 及其调用路径。' }}
        静态扫描无需调用模型。
      </div>
      <template v-else>
        <details v-if="scan.warnings.length" class="notice ti-warnings">
          <summary>扫描提示 · {{ scan.warnings.length }} 条，展开查看解析限制</summary>
          <div v-for="(w, i) in scan.warnings" :key="i">{{ w }}</div>
        </details>
        <ReviewCases v-if="tab === 'cases'" :key="scanJob.id" :points="result.points" :client="client" :scan="scan"
                     :scan-id="scanJob.id" :engines="data.engines" :on-error="onError" @update="loadResult"
                     @trace="(point) => navigate('impact', { api: point.apiId, change: point.changeId, path: point.pathId })"
                     @impact="navigate('impact')" />
        <Explore v-else :key="scanJob.id + tab" :scan="scan" :scan-id="scanJob.id" :client="client" :impact="tab === 'impact'"
                 :points="result.points" :busy="busy" :engine="engine" :on-error="onError"
                 @generate="generate" @engines="enginesOpen = true" @cases="api => navigate('cases', { api })" />
      </template>
    </template>

    <JenkinsSource v-if="jenkinsOpen && data" :service="service.name" :workspace="data" :loading="loading"
                   @refresh="refresh(true)" @close="jenkinsOpen=false" />
    <el-dialog v-model="enginesOpen" title="分析引擎" width="min(540px, 94vw)">
      <p class="sub">引擎用于根据变更证据生成测试点。API 路径和影响范围由静态扫描确定。</p>
      <button v-for="e in data.engines" :key="e.id" type="button" class="ti-option" :class="{ chosen: e.id === selectedEngine }"
              :disabled="!e.available" @click="selectedEngine = e.id; enginesOpen = false">
        <strong>{{ e.label }}</strong> {{ e.id === selectedEngine ? '✓' : '' }}
        <div class="sub">{{ e.id === 'rules' ? '内置规则 · 不发送到模型' : (e.runnerId ? '本地执行器 ' + e.runnerId : '模型直连') + ' · ' + e.kind + ' ' + (e.model || '') }}</div>
        <div v-if="!e.available">{{ e.reason || '暂不可用' }}</div>
      </button>
      <p class="muted">模型和执行器由服务端配置。可接入 OpenAI 兼容接口、Ollama，或通过本地执行器使用 Cursor Agent、Claude Code、Codex。使用本地智能体仍可能调用云端服务。</p>
    </el-dialog>
  </template>
</template>
