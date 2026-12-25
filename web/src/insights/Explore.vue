<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useRoute } from "vue-router";
import type { Api, Client, Scan, Point, Engine, Selection, Source, CallNode } from "./api";
import { kinds } from "./api";

const props = defineProps<{ scan: Scan; scanId: string; client: Client; impact: boolean; points: Point[];
  busy: boolean; engine?: Engine; onError: (err: unknown) => boolean }>();
defineEmits<{ generate: [selection: Selection]; engines: []; cases: [api: string] }>();
const route = useRoute();
const search = ref("");
const selected = ref(String(route.query.api || ""));
const changeId = ref(String(route.query.change || ""));
const pathId = ref(String(route.query.path || ""));
const chosen = ref<string[]>([]);
const source = ref<Source>();

const filter = ref("all");
const changes = computed(() => props.scan.changes.filter(c =>
  (!route.query.file || !props.impact || c.file === route.query.file || c.file === props.scan.primary+"/"+route.query.file) &&
  (filter.value === "all" || filter.value === c.kind || (filter.value === "unknown" && !c.apiIds.length))));
const change = computed(() => props.impact ? changes.value.find(c => c.id === changeId.value) || changes.value[0] : undefined);
const old = computed(() => change.value?.kind === "deleted");
const nodes = computed(() => (old.value ? props.scan.baseNodes : props.scan.nodes) || {});
const project = computed(() => Object.keys(props.scan.services || {}).length>1);
const crossOnly = ref(false);
const isCross = (ids:string[]) => ids.some(id => nodes.value[id].service !== nodes.value[ids[0]].service);
const eligible = (ids:string[]) => !change.value?.nodeId || ids.includes(change.value.nodeId);
// 基于当前查询范围中的完整路径聚合，避免把不可达的客户端声明算作服务依赖。
const pair = ref("");
const servicePairs = computed(() => {
  const index = new Map<string, {from:string; to:string; routes:Set<string>; paths:Set<string>}>();
  if (!project.value) return index;
  for (const entry of (old.value ? props.scan.baseApis : props.scan.apis) || []) {
    if (props.impact && !change.value?.apiIds.includes(entry.id)) continue;
    for (const p of entry.paths) {
      if (!eligible(p.nodes)) continue;
      for (let i=1; i<p.nodes.length; i++) {
        const src = nodes.value[p.nodes[i-1]];
        const dest = nodes.value[p.nodes[i]];
        if (!src.service || !dest.service || src.service===dest.service) continue;
        const key = JSON.stringify([src.service,dest.service]);
        let item = index.get(key);
        if (!item) {
          item = {from:src.service,to:dest.service,routes:new Set(),paths:new Set()};
          index.set(key,item);
        }
        item.routes.add(src.targets?.find(t=>t.id===dest.id)?.route || dest.label);
        item.paths.add(p.id);
      }
    }
  }
  return index;
});
function includePath(p:Api["paths"][number]) {
  if (!eligible(p.nodes)) return false;
  if (pair.value) return servicePairs.value.get(pair.value)?.paths.has(p.id);
  return !crossOnly.value || isCross(p.nodes);
}
function pickPair(key:string) {
  pair.value = key===pair.value ? "" : key;
  crossOnly.value = false;
  search.value = "";
  if (props.impact && !old.value) chosen.value = apis.value.slice(0,20).map(a=>a.id);
}
const apis = computed(() => (old.value ? props.scan.baseApis : props.scan.apis)?.filter(a =>
  (!props.impact || change.value?.apiIds.includes(a.id)) &&
  (!(crossOnly.value || pair.value) || a.paths.some(includePath)) &&
  [a.service,a.url,a.method,a.handler,a.title].join(" ").toLowerCase().includes(search.value.toLowerCase())) || []);
const api = computed(() => apis.value.find(a => a.id === selected.value) || apis.value[0]);
const paths = computed(() => api.value?.paths.filter(includePath) || []);
const path = computed(() => paths.value.find(p => p.id === pathId.value) || paths.value[0]);
const related = computed(() => props.points.filter(p => p.apiId === api.value?.id));
const rate = computed(() => props.scan.stats);
const coverage: Record<string,string> = {hit:"命中", missed:"未命中", unknown:"未知", nocode:"无探针"};
const labels: Record<string,string> = {
  method:"方法", field:"字段", http:"远程请求", sql:"数据库", redis:"缓存", mq:"消息队列",
  unresolved:"未解析", return:"分支返回", throw:"抛出异常"
};
const chain = computed(() => path.value?.nodes.map(id=>nodes.value[id]) || []);
const hops = computed(() => chain.value.flatMap((n,i) => {
  if (!n.service || (i && n.service===chain.value[i-1].service)) return [];
  const endpoint = chain.value[i-1]?.targets?.find(t=>t.id===n.id);
  return [{index:i, name:n.service, version:old.value && n.service===props.scan.primary
            ? undefined : props.scan.services?.[n.service], route:endpoint?.route || (i===0 && api.value ? api.value.method+" "+api.value.url : "")}];
}));
function jump(index:number) {
  show(chain.value[index],index);
  rail.value?.children[index]?.scrollIntoView({block:"nearest",behavior:"smooth"});
}
const rail = ref<HTMLOListElement>();
const position = ref(-1);
const readingSource = ref(false);
const codeBox = ref<HTMLElement>();
const modified = computed(() => new Set(old.value ? change.value?.baseLines : change.value?.lines));
function describe(p: Api["paths"][number], index: number) {
  const last = nodes.value[p.nodes[p.nodes.length-1]];
  return [String(index+1).padStart(2,"0"), last.service, last.label, p.condition].filter(Boolean).join("  ·  ");
}
function move(delta: number) {
  const item = paths.value[paths.value.findIndex(p => p.id === path.value?.id) + delta];
  if (item) pathId.value = item.id;
}
let reading: AbortController | undefined;
async function show(n?: CallNode, index = -1) {
  reading?.abort();
  source.value = undefined;
  position.value = index;
  readingSource.value = !!n?.file;
  if (!n?.file) return;
  const task = reading = new AbortController();
  try {
    const data = await props.client.source(props.scanId,n.id,old.value,task.signal);
    if (task.signal.aborted) return;
    source.value = data;
    await nextTick();
    const panel = codeBox.value;
    const line = panel?.querySelector<HTMLElement>(".modified");
    if (panel && line) panel.scrollTop = Math.max(0, line.offsetTop - panel.clientHeight / 3);
  } catch (err) { if (!task.signal.aborted) props.onError(err); }
  finally { if (!task.signal.aborted) readingSource.value = false; }
}
watch(change, c => {
  chosen.value = c?.apiIds.slice(0,20) || [];
  crossOnly.value = false;
  pair.value = "";
}, { immediate:true });
watch([path, change], ([p,c]) => {
  const index = Math.max(0, p?.nodes.indexOf(c?.nodeId || "") ?? 0);
  show(nodes.value[c?.nodeId || p?.nodes[index] || ""], p ? index : -1);
}, { immediate:true });
onBeforeUnmount(() => reading?.abort());
</script>

<template>
  <div class="ti-summary">
    <b v-if="project">{{ Object.keys(scan.services || {}).length }} 个服务</b>
    <b>{{ scan.apis.length }} 个 API</b>
    <span>已解析调用 {{ rate.resolved }} / {{ rate.calls }}</span>
    <span v-if="impact">{{ scan.changes.length }} 处变更 · {{ scan.changes.filter(c => !c.apiIds.length).length }} 处待排查</span>
    <span class="spacer"></span><span>静态路径 · 分支与实际执行情况请结合覆盖率核对</span>
  </div>
  <section v-if="project" class="card ti-relations">
    <header><b>{{ impact ? "变更涉及的服务调用" : "项目服务调用" }}</b>
      <span v-if="servicePairs.size" class="muted">点击服务对筛选接口和路径</span>
      <button v-if="pair" type="button" @click="pickPair('')">查看全部</button>
    </header>
    <div v-if="servicePairs.size">
      <button v-for="[key,edge] in servicePairs" :key="key" type="button" :aria-pressed="key===pair"
              :title="[...edge.routes].join(' · ')" @click="pickPair(key)">
        <strong>{{ edge.from }}</strong> <span>→</span> <strong>{{ edge.to }}</strong>
        <small>{{ edge.routes.size }} 个下游路由</small>
      </button>
    </div>
    <p v-else class="muted">当前范围没有匹配的跨服务路径，请核对客户端的目标服务名、HTTP 方法和路由。</p>
  </section>
  <div class="ti-grid" :class="{ impact }">
    <section v-if="impact" class="card">
      <h3>代码变更</h3>
      <el-select v-model="filter">
        <el-option value="all" label="全部变化" />
        <el-option v-for="(label,id) in kinds" :key="id" :value="id" :label="label"/>
        <el-option value="unknown" label="待人工核对"/>
      </el-select>
      <div class="ti-list">
        <button v-for="c in changes" :key="c.id" class="ti-option" :class="{chosen:c===change}"
                @click="changeId=c.id; selected=''; pathId=''">
          <strong>{{ c.file.split('/').pop() }}</strong>
          <div>{{ kinds[c.kind] }} · L{{ (c.lines[0] || c.baseLines[0]) }} · {{ c.apiIds.length }} 个接口</div>
          <span class="muted">{{ c.file }}</span>
        </button>
        <p v-if="!changes.length">当前范围无变更</p>
      </div>
    </section>
    <section class="card">
      <h3>{{ impact ? (old ? "基线接口" : "受影响接口") : "接口目录" }} · {{ apis.length }}</h3>
      <label v-if="project" class="cross-filter"><input v-model="crossOnly" type="checkbox" @change="pair=''"/>仅看跨服务路径</label>
      <el-input v-model="search" placeholder="搜索服务、路由或方法" clearable/>
      <button v-if="impact && !old && (pair || crossOnly || search)" type="button" class="pick-visible"
              @click="chosen=apis.slice(0,20).map(a=>a.id)">仅勾选当前结果（最多 20 个）</button>
      <div class="ti-list">
        <div v-for="a in apis" :key="a.id" class="ti-row">
          <input v-if="impact && !old" v-model="chosen" type="checkbox" :value="a.id" :aria-label="a.url"/>
          <button class="ti-option" :class="{chosen:api===a}" @click="selected=a.id; pathId=''">
            <span v-if="a.service" class="service-label">{{ a.service }}</span>
            <strong>{{ a.method }} {{ a.url }}</strong>
            <div>{{ a.handler }} · {{ a.paths.length }} 条路径</div>
            <span v-if="change?.possibleApiIds.includes(a.id)">候选调用</span>
          </button>
        </div>
        <p v-if="!apis.length">{{ change?.reason || "没有匹配的 API" }}</p>
      </div>
    </section>
    <section class="card ti-trace">
      <div v-if="change">
        <div class="ti-row"><h3>变更证据</h3><span class="spacer"></span>
          <el-button @click="$emit('engines')">{{ engine?.label || '选择引擎' }}</el-button>
          <el-button v-if="!old" type="primary" :loading="busy" :disabled="scan.stale || !chosen.length || chosen.length>20 || !engine?.available"
            @click="$emit('generate',{apiIds:chosen,changeIds:[change.id],pathId:path?.id})">生成测试点 ({{ chosen.length }})</el-button>
        </div>
        <p v-if="old">删除逻辑按基线追溯</p>
        <p v-if="!old && change.apiIds.length>20">已默认勾选前 20 个接口，请分批选择其余接口。</p>
        <p v-if="!old && change.baseApiIds?.length">基线关联 {{ change.baseApiIds.length }} 个接口 · {{ scan.baseApis?.filter(a=>change?.baseApiIds?.includes(a.id)).map(a=>a.method+' '+a.url).join('、') }}</p>
        <p v-if="chosen.length>20">单批最多选择 20 个接口</p>
        <details class="ti-diff" :open="!path">
          <summary>{{ change.file.split('/').pop() }} · {{ kinds[change.kind] }} {{ change.lines.length || change.baseLines.length }} 行 · L{{ change.lines[0] || change.baseLines[0] }}</summary>
          <div class="ti-code"><div v-for="line in change.code" :key="line.nr"><b>{{ line.nr }}</b> {{ line.text }}</div></div>
          <p v-if="change.code.length < (change.lines.length || change.baseLines.length)">仅显示前 200 行</p>
        </details>
      </div>
      <div v-if="api && path" class="flow" :class="{divided:change}">
        <header class="ti-row">
          <span v-if="api.service" class="service-label">{{ api.service }}</span><span class="verb">{{ api.method }}</span><strong class="route">{{ api.url }}</strong>
          <span class="spacer"></span>
          <el-button v-if="related.length" link type="primary" @click="$emit('cases',api.id)">{{ related.length }} 个测试点 ↗</el-button>
        </header>
        <div class="ti-row path-heading">
          <strong>调用路径</strong><span>{{ chain.length }} 个节点</span>
          <span class="spacer"></span>
          <template v-if="paths.length>1">
            <button type="button" aria-label="上一条路径" :disabled="path===paths[0]" @click="move(-1)">‹</button>
            <span>{{ paths.indexOf(path)+1 }} / {{ paths.length }}</span>
            <button type="button" aria-label="下一条路径" :disabled="path===paths[paths.length-1]" @click="move(1)">›</button>
          </template>
        </div>
        <el-select v-if="paths.length>1" :model-value="path.id" aria-label="选择调用分支" @change="pathId=$event">
          <el-option v-for="(p,i) in paths" :key="p.id" :value="p.id" :label="describe(p,i)" />
        </el-select>
        <div v-if="path.condition" class="condition"><span>分支条件</span><code>{{ path.condition }}</code></div>
        <p v-if="path.uncertain || path.truncated" class="notice">{{ path.uncertain ? '包含候选调用' : '' }} {{ path.truncated ? '循环或深度限制，路径已截断' : '' }}</p>
        <div v-if="project && hops.length>1" class="service-map" aria-label="跨服务路径">
          <template v-for="(hop,i) in hops" :key="hop.index">
            <span v-if="i" aria-hidden="true">→</span>
            <button type="button" @click="jump(hop.index)"
                    :class="{active:position>=hop.index && position<(hops[i+1]?.index??chain.length)}">
              <strong>{{ hop.name }}</strong>
              <small>{{ hop.version || '基线版本' }}</small>
              <code>{{ hop.route }}</code>
            </button>
          </template>
        </div>
        <ol ref="rail" class="ti-chain" aria-label="调用顺序">
          <li v-for="(n,i) in chain" :key="i" :class="{focus:i===position, changed:n.id===change?.nodeId}">
            <div v-if="i && n.service && n.service!==chain[i-1].service" class="handoff">
              <b>HTTP</b> {{ chain[i-1].service }} → {{ n.service }}
              <code>{{ chain[i-1].targets?.find(t=>t.id===n.id)?.route }}</code>
            </div>
            <button type="button" :aria-pressed="i===position" @click="show(n,i)">
              <span class="step">{{ String(i+1).padStart(2,'0') }}</span>
              <span class="method">
                <span class="meta">
                  <b v-if="n.service" class="service-label">{{ n.service }}</b>
                  <span>{{ i===0 ? '接口入口' : labels[n.kind] || n.kind }}</span>
                  <strong v-if="n.id===change?.nodeId">{{ old ? '已删除' : '本次变更' }}</strong>
                  <span v-if="n.file" :title="n.file">{{ n.file.split('/').pop() }} · L{{ n.start }}</span>
                </span>
                <code>{{ n.label }}</code>
                <small v-if="n.remote?.length" class="remote-info">{{ n.remote.map(r=>r.method+' '+r.host+r.url).join(' · ') }} {{ n.targets?.length ? '' : '· 路由待核对' }}</small>
              </span>
              <span class="arrow" aria-hidden="true">›</span>
            </button>
          </li>
        </ol>
      </div>
      <section v-if="source" class="ti-source">
        <div class="ti-row"><b>节点源码</b><span>{{ source.file }} {{ source.truncated ? '· 仅显示前 400 行' : '' }}</span></div>
        <div ref="codeBox" class="ti-code" tabindex="0" aria-label="源码与行覆盖">
          <div v-for="l in source.lines" :key="l.nr" :class="{modified:source.file===change?.file && modified.has(l.nr)}"><b>{{ l.nr }}</b><span v-if="!old" :class="l.unit">单测 {{ coverage[l.unit] }}</span><span v-if="!old" :class="l.runtime">运行 {{ coverage[l.runtime] }}</span><code>{{ l.text }}</code></div>
        </div>
      </section>
      <p v-else-if="readingSource" class="muted">正在读取节点源码…</p>
      <p v-else-if="position>=0 && chain[position]" class="muted">此节点缺少源码位置，可查看上游调用方法。</p>
    </section>
  </div>
</template>

<style scoped>
.ti-trace {container-type:inline-size}
.ti-diff {margin-top:12px;font-size:13px;color:var(--ink-2)}
.ti-diff summary {cursor:pointer;overflow-wrap:anywhere}
.ti-diff summary:hover {color:var(--accent)}
.flow.divided {border-top:1px solid var(--line);margin-top:18px;padding-top:20px}
.verb,.step,.method code,.route,.condition code,.ti-source code {font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
.verb {padding:4px 8px;background:var(--accent-soft);color:var(--accent);font-size:12px;border-radius:5px;font-weight:700}
.route {font-size:16px;flex:1 1 160px;overflow-wrap:anywhere}
.path-heading {margin:18px 0 10px;font-size:12px;color:var(--ink-2);gap:9px;font-variant-numeric:tabular-nums}
.path-heading strong {font-size:14px;color:var(--ink)}
.path-heading button,.ti-chain button {font:inherit;cursor:pointer;color:var(--ink);border:1px solid var(--line);background:var(--surface)}
.path-heading button {font-size:20px;width:27px;height:27px;line-height:1;border-radius:6px;padding:0 0 2px}
.path-heading button:disabled {opacity:.4;cursor:default}
.path-heading button:enabled:hover,.ti-chain button:hover {border-color:var(--accent);background:var(--hover)}
.flow .el-select {width:100%;min-width:0}
.condition {display:flex;align-items:baseline;gap:10px;margin:12px 0;background:var(--surface-2);border-left:3px solid var(--line-strong);padding:9px 12px;color:var(--ink-2);font-size:12px}
.condition span {flex:none}
.condition code {overflow-wrap:anywhere;line-height:1.6;color:var(--ink)}
.ti-chain {margin:15px 0 20px;padding:0;list-style:none;display:block}
.ti-chain li {position:relative;--rail:17px;padding-left:42px}
.ti-chain li+li {padding-top:16px}
.ti-chain li::before,.ti-chain li::after {position:absolute;content:"";left:var(--rail);width:2px;background:var(--line-strong)}
.ti-chain li:not(:first-child)::before {top:0;bottom:50%}
.ti-chain li:not(:last-child)::after {top:50%;bottom:0}
.ti-chain li+li::after {top:calc(50% + 8px)}
.ti-chain button {width:100%;position:relative;display:flex;align-items:center;padding:12px 14px;text-align:left;gap:10px;border-radius:8px}
.step {position:absolute;left:-40px;z-index:1;border-radius:50%;background:var(--surface);border:1px solid var(--line-strong);width:28px;height:28px;display:grid;place-items:center;font-size:12px;color:var(--ink-2);font-weight:600}
.method {min-width:0;flex:1}
.method code {font-size:14px;display:block;line-height:1.55;overflow-wrap:anywhere;font-weight:600}
.meta {display:flex;align-items:center;gap:8px;font-size:12px;color:var(--ink-2);margin-bottom:4px;line-height:1.6}
.meta span:first-child {flex:none}
.meta span[title] {margin-left:auto;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;direction:rtl;unicode-bidi:plaintext}
.meta strong {font-weight:600;flex:none;background:var(--notice-bg);color:var(--notice-ink);padding:0 6px;border-radius:4px;border:1px solid var(--notice-line)}
.arrow {font-size:20px;color:var(--ink-3)}
.focus button {background:var(--accent-soft);border-color:var(--accent)}
.focus .step {background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.focus .arrow,.focus code {color:var(--accent)}
.ti-source {padding-top:14px;border-top:1px solid var(--line)}
.ti-source .ti-row {font-size:13px;gap:7px}
.ti-source .ti-row span {color:var(--ink-2);font-size:12px}
.ti-source .ti-code {position:relative;border:1px solid var(--line);border-radius:7px;margin-bottom:0;padding:6px 0;max-height:330px;tab-size:4}
.ti-code b {display:inline-block;min-width:32px;text-align:right;margin-right:10px;font-weight:400}
.ti-source .ti-code span {display:inline-block;margin-right:9px;color:var(--ink-3);font:11px/1.8 system-ui;min-width:60px}
.ti-source .ti-code .hit {background:var(--src-covered);color:var(--ink)}
.ti-source .ti-code .missed {background:var(--src-missed);color:var(--ink)}
.ti-source .modified {box-shadow:inset 3px 0 var(--accent)}
@container(max-width:440px){
  .meta {flex-wrap:wrap;gap:4px 8px}
  .meta span[title] {flex-basis:100%;text-align:left}
  .ti-chain button {padding:9px}
  .method code {font-size:13px}
  .condition {flex-direction:column;gap:3px}
}
.service-label {font-size:12px;color:var(--accent);font-weight:600;display:block}
.cross-filter {display:flex;align-items:center;gap:6px;font-size:13px;margin:8px 0 13px;cursor:pointer}
.handoff {display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:6px 9px;margin-bottom:10px;color:var(--ink-2);background:var(--surface-2);border-radius:5px;font-size:12px}
.handoff b {color:var(--accent)}
.remote-info {display:block;margin-top:5px;overflow-wrap:anywhere;color:var(--ink-2)}
.meta {flex-wrap:wrap}
.service-map {display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:14px 0;color:var(--ink-2)}
.service-map button {cursor:pointer;display:grid;gap:3px;min-width:0;flex:1 1 142px;text-align:left;font:inherit;color:var(--ink);background:var(--surface-2);border:1px solid var(--line);padding:10px 12px;border-radius:7px;overflow-wrap:anywhere}
.service-map button:hover,.service-map button.active {border-color:var(--accent);background:var(--accent-soft)}
.service-map small {color:var(--ink-2)}
.service-map code {color:var(--accent);font-size:12px}
.ti-chain .handoff {position:relative;z-index:1}
.ti-relations {font-size:13px;margin-bottom:14px}
.ti-relations header,.ti-relations>div {display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.ti-relations>div {margin-top:12px;max-height:180px;overflow:auto}
.ti-relations button,.pick-visible {font:inherit;cursor:pointer;color:var(--accent);background:none;border:0;padding:0}
.pick-visible {font-size:12px;margin-top:9px}
.ti-relations>div button {display:flex;align-items:center;gap:9px;flex-wrap:wrap;overflow-wrap:anywhere;padding:9px 13px;color:var(--ink);border:1px solid var(--line);border-radius:7px}
.ti-relations button span {color:var(--accent)}
.ti-relations button small {color:var(--ink-2);font-size:12px}
.ti-relations>div button:hover,.ti-relations button[aria-pressed=true] {border-color:var(--accent);background:var(--accent-soft)}
</style>
