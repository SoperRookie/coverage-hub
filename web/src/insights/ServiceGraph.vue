<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import { useRoute,useRouter } from "vue-router";
import PageHeader from "../components/PageHeader.vue";
import type { ServiceRow } from "../api";
import { insights, active, jobStates, type Workspace, type Job, type Result, type Api } from "./api";
import { topology, layout, type RoutePath, type Hop } from "./topology";

const props = defineProps<{project:{name:string;label:string;services:ServiceRow[]};onError:(e:unknown)=>boolean}>();
const router=useRouter(), route=useRoute();
const lifetime=new AbortController();
const rows=computed(()=>props.project.services);
const names=computed(()=>rows.value.map(s=>s.name));
const focus=computed(()=>typeof route.query.focus==="string" && names.value.includes(route.query.focus)?route.query.focus:"");
const versions = shallowRef<Record<string, Workspace["versions"]>>({});
const chosen = ref<Record<string,string>>({});
const scope = computed(()=>Object.fromEntries(Object.entries(chosen.value).filter(([,v])=>v)));
const owner=ref("");
const snapshot=shallowRef<Result>();
const task=shallowRef<Job>();
const waiting=ref(true), disabled=ref(false), failure=ref("");
const settings=ref(false);
const anchor=ref("");
const search=ref("");
const filter=ref("all");
let timer:number|undefined;
let seq=0;
const client=(name:string)=>insights(name,lifetime.signal);
const count=computed(()=>Object.keys(scope.value).length);
const scan=computed(()=>snapshot.value?.result);
const versionsUsed=computed(()=>scan.value?.services || {});
const origin=computed(()=>snapshot.value?.job);
const network=computed(()=>scan.value?topology(scan.value,owner.value):{entries:new Map<string,Api[]>(),edges:[]});
const diagram=computed(()=>layout(names.value,network.value.edges));
const inbound=computed(()=>network.value.edges.filter(e=>e.to===focus.value));
const outbound=computed(()=>network.value.edges.filter(e=>e.from===focus.value));
const entries=computed(()=>network.value.entries.get(focus.value)||[]);
const linked=computed(()=>new Set(network.value.edges.flatMap(e=>[e.from,e.to])));
const pending=computed(()=>names.value.filter(n=>!versions.value[n]?.length));
const chosenPair=ref("");
const matches=computed(()=> {
  const q=search.value.trim().toLowerCase();
  const matchesText=(text:string)=>text.toLowerCase().includes(q);
  const out:{key:string;title:string;detail:string;api:Api;path?:RoutePath;hop?:Hop;group:string}[]=[];
  for (const edge of [...inbound.value,...outbound.value]) {
    const group=edge.from===focus.value ? "out":"in";
    if (filter.value!=="all" && filter.value!==group) continue;
    if (chosenPair.value && JSON.stringify([edge.from,edge.to])!==chosenPair.value) continue;
    const seen=new Set<string>();
    for (const h of edge.calls) {
      const key=JSON.stringify([h.api.id,h.caller,h.callee,h.endpoint]);
      if (seen.has(key)) continue;
      const title=h.from+" → "+h.to+" · "+h.endpoint;
      const detail=h.api.method+" "+h.api.url+" · "+h.path.nodes.slice(0,h.index+1).map(n=>scan.value!.nodes[n].label).join(" → ");
      if (!matchesText(title+" "+detail)) continue;
      seen.add(key);
      out.push({key,title,detail,api:h.api,path:h.path,hop:h,group});
    }
  }
  if (!chosenPair.value && ["all","own"].includes(filter.value)) {
    for (const api of entries.value) {
      const title=api.method+" "+api.url;
      if (matchesText(title+" "+api.handler+" "+api.title))
        out.push({key:api.id,title,detail:api.handler+" · "+api.paths.length+" 条静态路径",api,group:"own"});
    }
  }
  return out;
});
const sample = computed(() => matches.value.find(item=>item.hop));
const stops = computed(()=> {
  const item=sample.value, graph=scan.value;
  if (!item?.path || !graph) return [];
  const rows:{service:string;route:string;methods:string[]}[]=[];
  for (const [i,key] of item.path.nodes.entries()) {
    const node=graph.nodes[key];
    if (!node.service) continue;
    if (rows.at(-1)?.service!==node.service) {
      const source=graph.nodes[item.path.nodes[i-1]];
      const endpoint=source?.targets?.find(v=>v.id===key)?.route;
      rows.push({service:node.service,route:endpoint || (i===0 ? item.api.method+" "+item.api.url : node.label),methods:[]});
    }
    rows[rows.length-1].methods.push(node.label);
  }
  return rows;
});
const limit=ref(30);
function pick(name="",group="all",edge?:{from:string;to:string}) {
  filter.value=group;
  chosenPair.value=edge ? JSON.stringify([edge.from,edge.to]) : "";
  search.value="";
  limit.value=30;
  router.replace({query:{...route.query,focus:name||undefined}});
}
function selectJob(service:string,job:Job,api?:Api,path?:RoutePath) {
  router.push({name:"insights",params:{project:props.project.name,tab:"apis"},
    query:{service,head:job.head,base:job.base||"",archive:job.archive||undefined,run:job.id,
      peers:JSON.stringify(job.peers||{}),api:api?.id,path:path?.id}});
}
function serviceView(service:string) {
  router.push({name:"insights",params:{project:props.project.name,tab:"apis"},query:{service}});
}
function handle(e:unknown) {
  if (!lifetime.signal.aborted) {
    failure.value=e instanceof Error ? e.message : "获取项目扫描失败";
    props.onError(e);
  }
}
async function readJob(name:string, id:string, ticket:number) {
  const res=await client(name).result(id);
  if (ticket!==seq) return;
  task.value=res.job;
  if (active(res.job)) {
    timer=window.setTimeout(()=>readJob(name,id,ticket).catch(handle),1800);
  } else if (res.result) {
    owner.value=name;
    snapshot.value=res;
    task.value=undefined;
    if (!focus.value) pick(network.value.edges[0]?.from || name);
    else pick(focus.value);
  }
}
async function load() {
  const ticket=++seq;
  window.clearTimeout(timer);
  failure.value="";
  waiting.value=true;
  try {
    let first=rows.value[0].name;
    let data=await client(first).workspace();
    if (ticket!==seq) return;
    disabled.value=!data.enabled;
    if (!data.enabled) return;
    if (!data.versions.length) {
      const alternate=Object.entries(data.peers||{}).find(([,v])=>v.length);
      if (alternate) {
        first=alternate[0];
        data=await client(first).workspace();
      }
    }
    const all={...data.peers,[first]:data.versions};
    versions.value=all;
    chosen.value=Object.fromEntries(names.value.map(name=>{
      const list=all[name]||[];
      const runtime=rows.value.find(s=>s.name===name)?.version;
      return [name,list.find(r=>r.version===runtime)?.version || list[0]?.version || ""];
    }));
    const candidates:{service:string;job:Job;scope:Record<string,string>}[]=[];
    function collect(service:string,workspace:Workspace) {
      for (const job of workspace.jobs) {
        if (job.kind!=="scan" || (job.status!=="done" && !active(job))) continue;
        const scope = {...job.peers,[service]:job.head};
        if (!Object.keys(scope).every(k=>names.value.includes(k))) continue;
        if (Object.keys(scope).length<2 && count.value>1) continue;
        candidates.push({service,job,scope});
      }
    }
    collect(first,data);
    // 搜索项目内由不同变更服务发起的有效快照。分批读取以限制并发请求数。
    const others=names.value.filter(n=>n!==first && all[n]?.length);
    for (let i=0; i<others.length; i+=4) {
      if (ticket!==seq) return;
      await Promise.all(others.slice(i,i+4).map(async n=>collect(n,await client(n).workspace())));
    }
    if (ticket!==seq) return;
    const best=candidates.sort((a,b)=>Object.keys(b.scope).length-Object.keys(a.scope).length ||
      b.job.createdAt.localeCompare(a.job.createdAt))[0];
    if (best) {
      chosen.value=Object.fromEntries(names.value.map(n=>[n,best.scope[n] || ""]));
      await readJob(best.service,best.job.id,ticket);
    } else {
      snapshot.value=undefined;
      task.value=undefined;
      settings.value=true;
    }
  } catch(e) { handle(e); }
  finally { if (ticket===seq) waiting.value=false; }
}
async function start() {
  if (waiting.value || !count.value || count.value>31) return;
  const ticket=++seq;
  const [service,head] = Object.entries(scope.value)[0];
  const peers=Object.fromEntries(Object.entries(scope.value).slice(1));
  failure.value="";
  waiting.value=true;
  try {
    const {job}=await client(service).scan(head,null,null,peers);
    if (ticket!==seq) return;
    task.value=job;
    settings.value=false;
    await readJob(service,job.id,ticket);
  } catch(e) { handle(e); }
  finally { if (ticket===seq) waiting.value=false; }
}
watch([filter,search,chosenPair],()=>{limit.value=30});
onMounted(load);
onBeforeUnmount(()=>{seq++;lifetime.abort();window.clearTimeout(timer)});
</script>

<template>
  <PageHeader title="服务调用图" :crumbs="[{label:'测试洞察',to:'/insights'},{label:project.label}]">
    <template #meta>按 Java 源码静态解析 · 箭头指向被调用服务</template>
    <template #actions>
      <el-button :loading="waiting" @click="load">刷新</el-button>
      <el-button v-if="!disabled" @click="settings=!settings">选择服务版本</el-button>
      <el-button v-if="!disabled" type="primary" :loading="!!task && active(task)" :disabled="waiting || !count || count>31" @click="start">
        {{ scan ? "重新扫描项目" : "扫描项目" }}
      </el-button>
    </template>
  </PageHeader>
  <nav class="ti-tabs">
    <button class="current">服务调用图</button>
    <button @click="serviceView(focus || owner || names[0])">API 全景</button>
    <button @click="$router.push({name:'insights',params:{project:project.name,tab:'impact'},query:{service:focus || owner || names[0]}})">新增影响</button>
    <button v-if="origin && origin.base" @click="$router.push({name:'insights',params:{project:project.name,tab:'impact'},query:{service:owner,head:origin.head,base:origin.base,peers:JSON.stringify(origin.peers||{}),run:origin.id,archive:origin.archive||undefined}})">本次变更 ↗</button>
  </nav>
  <div v-if="disabled" class="card empty">请在 <router-link to="/settings?tab=general">系统设置</router-link> 开启测试洞察。</div>
  <div v-else-if="waiting && !scan" class="card empty">正在读取项目服务与调用关系…</div>
  <template v-else>
    <div v-if="failure || task?.error" class="notice">{{ failure || task?.error }}</div>
    <div v-if="task && active(task)" class="notice">项目扫描{{ jobStates[task.status] }}，完成后自动更新调用图。</div>
    <div v-if="settings" class="card">
      <div class="ti-row">
        <b>选择版本 · 已选 {{ count }} 个服务</b><span class="muted">清空版本可排除该服务，单次最多 31 个服务。</span>
      </div>
      <div class="ti-peer-list">
        <label v-for="name in names" :key="name">{{ name }}
          <el-select v-if="versions[name]?.length" v-model="chosen[name]" clearable filterable placeholder="选择源码版本">
            <el-option v-for="r in versions[name]" :key="r.version" :value="r.version" :label="r.version"/>
          </el-select>
          <div v-else>等待 Jenkins 同步 · <button class="link" @click="serviceView(name)">接入说明</button></div>
        </label>
      </div>
    </div>
    <p v-if="scan?.stale" class="notice">部分服务已更新源码，请重新扫描项目。</p>
    <section class="card diagram">
      <header class="ti-row">
        <h3>项目依赖</h3><span>{{ names.length }} 个服务</span><span>·</span><span>{{ network.edges.length }} 组调用关系</span>
        <span class="spacer"></span>
        <span v-if="origin" class="muted">{{ origin.createdAt.replace('T',' ').slice(0,19) }} · 源码快照</span>
        <button v-if="focus" class="link" @click="pick()">全部服务</button>
      </header>
      <p v-if="!scan && !task" class="muted">选择版本后点击「扫描项目」，查看已解析的服务依赖。</p>
      <p v-else-if="scan && !network.edges.length" class="muted">未识别到跨服务调用。请检查参与扫描的服务、客户端目标和入口路由。</p>
      <div v-if="focus && scan" class="flow-summary" aria-live="polite">
        <b>{{ focus }}</b><span>{{ inbound.length }} 个上游</span><span>{{ outbound.length }} 个下游</span>
        <span>{{ entries.length }} 个入口</span>
        <button v-if="focus && sample && origin" class="link" @click="selectJob(owner,origin,sample.api,sample.path)">查看方法链 ↗</button>
      </div>
      <div class="canvas">
        <div class="drawing" :style="{width:diagram.w+'px',height:diagram.h+'px'}">
          <svg :width="diagram.w" :height="diagram.h" aria-hidden="true">
            <defs>
              <marker v-for="color in ['accent','ink-3']" :key="color" :id="'arrow-'+color" viewBox="0 0 9 9" refX="8" refY="4.5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M0 0 L9 4.5 L0 9 Z" :fill="'var(--'+color+')'"/>
              </marker>
            </defs>
            <g v-for="edge in diagram.links" :key="edge.from+'→'+edge.to">
              <path :d="edge.bridge" fill="none" :class="{dim:focus && ![edge.from,edge.to].includes(focus)}"
                    :stroke="!focus || [edge.from,edge.to].includes(focus)?'var(--accent)':'var(--ink-3)'"
                    stroke-width="2" :marker-end="'url(#arrow-'+(!focus || [edge.from,edge.to].includes(focus)?'accent':'ink-3')+')'"/>
              <path :d="edge.bridge" fill="none" stroke="transparent" stroke-width="14" class="edge-hit" @click="pick(edge.from,'out',edge)">
                <title>{{ edge.from }} → {{ edge.to }} · {{ edge.routes.size }} 个路由</title>
              </path>
            </g>
          </svg>
          <button v-for="b in diagram.boxes" :key="b.name" type="button" :aria-pressed="focus===b.name"
                  :style="{left:b.x+'px',top:b.y+'px',width:diagram.width+'px',height:diagram.height+'px'}"
                  :class="{selected:focus===b.name,dim:focus && focus!==b.name && !network.edges.some(e=>[e.from,e.to].includes(focus)&&[e.from,e.to].includes(b.name))}"
                  @click="pick(b.name)">
            <strong :title="b.name">{{ b.name }}</strong>
            <small v-if="!versionsUsed[b.name]">{{ versions[b.name]?.length ? '待扫描' : '等待 Jenkins 同步' }}</small>
            <small v-else>{{ versionsUsed[b.name] }} · {{ network.entries.get(b.name)?.length || 0 }} 个 API</small>
            <small v-if="versionsUsed[b.name] && !linked.has(b.name)">暂无匹配的跨服务路径</small>
          </button>
        </div>
      </div>
      <div v-if="sample && stops.length" class="route-steps" aria-label="所选服务相关路径">
        <template v-for="(stop,i) in stops" :key="i">
          <span v-if="i" aria-hidden="true">→</span>
          <button type="button" :class="{here:stop.service===focus}" @click="pick(stop.service)" :title="stop.methods.join(' → ')">
            <b>{{ stop.service }}</b>
            <code>{{ stop.route }}</code>
            <small>{{ stop.methods[0] }}</small>
          </button>
        </template>
      </div>
      <div v-if="network.edges.length" class="ti-row edges">
        <button v-for="e in network.edges" :key="e.from+'→'+e.to" @click="pick(e.from,'out',e)">
          {{ e.from }} → {{ e.to }} · {{ e.routes.size }} 个路由
        </button>
      </div>
      <details v-if="scan?.warnings.length"><summary>解析提示 · {{ scan.warnings.length }}</summary>
        <p v-for="(w,i) in scan.warnings" :key="i">{{ w }}</p>
      </details>
    </section>
    <section v-if="focus" class="card drill">
      <header class="ti-row"><h3>{{ focus }}</h3><span class="muted">{{ versionsUsed[focus] }}</span>
        <span class="spacer"></span><button class="link" @click="serviceView(focus)">单服务分析 ↗</button>
      </header>
      <div class="neighbors">
        <div><b>上游调用方 · {{ inbound.length }}</b>
          <button v-for="e in inbound" :key="e.from" @click="pick(e.from)">{{ e.from }} → {{ focus }}</button>
          <span v-if="!inbound.length">暂无已解析的上游</span>
        </div>
        <div><b>下游依赖 · {{ outbound.length }}</b>
          <button v-for="e in outbound" :key="e.to" @click="pick(e.to)">{{ focus }} → {{ e.to }}</button>
          <span v-if="!outbound.length">暂无已解析的下游</span>
        </div>
      </div>
      <div class="ti-row filters">
        <button v-for="(label,id) in {all:'全部',in:'谁调用它',out:'它调用谁',own:'本服务 API'}" :key="id" :class="{current:filter===id && !chosenPair}" @click="pick(focus,id)">{{ label }}</button>
        <el-input v-model="search" clearable placeholder="搜索接口或方法" style="width:210px"/>
      </div>
      <p v-if="chosenPair" class="muted">已筛选服务对 <button class="link" @click="pick(focus)">清除</button></p>
      <p v-if="!matches.length" class="muted">{{ versionsUsed[focus] ? '当前范围内没有匹配的路径。' : '此服务缺少扫描快照，请先检查源码同步和版本选择。' }}</p>
      <button v-for="item in matches.slice(0,limit)" :key="item.key" class="path-row" @click="origin && selectJob(owner,origin,item.api,item.path)">
        <small>{{ item.group==='own' ? '服务入口' : item.group==='in' ? '上游调用' : '下游请求' }}</small>
        <span><b>{{ item.title }}</b><em>{{ item.detail }}</em></span>
        <small v-if="item.path?.uncertain">候选</small><span>查看方法链 ›</span>
      </button>
      <button v-if="matches.length>limit" class="link" @click="limit+=30">查看更多 · 剩余 {{ matches.length-limit }} 条</button>
    </section>
  </template>
</template>

<style scoped>
.diagram,.drill {margin-top:16px}
.card {padding:18px 20px;min-width:0}
.card h3 {overflow-wrap:anywhere}
h3 {font-size:16px;margin:0}
header {font-size:13px}
button {cursor:pointer;font:inherit;border:none;background:none;color:inherit}
.link,summary {color:var(--accent);cursor:pointer}
.canvas {overflow:auto;max-height:50vh;margin:12px 0 8px;border-radius:9px;border:1px solid var(--line);
  background:radial-gradient(var(--line) 1px,transparent 1px) 0 0/18px 18px var(--surface-2)}
.drawing {margin:auto;position:relative}
.drawing button {position:absolute;display:grid;align-content:center;gap:5px;background:var(--surface);border:1px solid var(--line-strong);
  border-radius:9px;box-shadow:var(--shadow);text-align:left;padding:10px 15px}
.drawing strong,.drawing small {white-space:nowrap;text-overflow:ellipsis;overflow:hidden;min-width:0}
.drawing small,.neighbors span,.path-row em {font-size:12px;color:var(--ink-2)}
.drawing button.selected,.drawing button:hover {border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-soft)}
.drawing button.selected strong {color:var(--accent)}
.dim {opacity:.48}
.edge-hit {cursor:pointer}
.edges {padding-top:8px;max-height:144px;overflow:auto}
.edges button,.filters button,.neighbors button {font-size:13px;background:var(--surface-2);border:1px solid var(--line);padding:6px 11px;border-radius:6px;overflow-wrap:anywhere}
.edges button:hover,.filters button.current,.neighbors button:hover {background:var(--accent-soft);color:var(--accent);border-color:var(--accent)}
details {margin:15px 0 0;font-size:13px;max-height:150px;overflow:auto}
.neighbors {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:12px;margin:18px 0}
.neighbors div {display:flex;align-items:center;gap:9px;flex-wrap:wrap;padding:14px;border-radius:8px;background:var(--surface-2);font-size:13px}
.neighbors b {flex-basis:100%}
.filters {margin-bottom:12px}
.path-row {width:100%;display:flex;gap:14px;text-align:left;padding:15px 4px;border-top:1px solid var(--line);align-items:center;font-size:13px}
.path-row:hover {background:var(--hover)}
.path-row span:first-of-type {flex:1;min-width:0;overflow-wrap:anywhere}
.path-row span:last-of-type,.path-row small {color:var(--accent);font-size:12px}
.path-row em {display:block;margin-top:6px;font-style:normal}
@media(max-width:660px){.path-row {align-items:flex-start;flex-wrap:wrap}.path-row span:first-of-type{flex-basis:68%}.path-row span:last-of-type{display:none}}
.flow-summary,.route-steps {display:flex;align-items:center;flex-wrap:wrap;gap:8px 15px;font-size:13px;color:var(--ink-2);margin-top:12px}
.flow-summary b {color:var(--ink)}
.flow-summary button {margin-left:auto}
.route-steps {gap:9px;max-height:220px;overflow:auto}
.route-steps button {flex:1 1 145px;min-width:0;text-align:left;display:grid;gap:6px;background:var(--surface-2);padding:12px 14px;border-radius:6px;border:1px solid var(--line);overflow-wrap:anywhere}
.route-steps b {color:var(--ink)}
.route-steps small {font-size:12px}
.route-steps code {font-size:13px;color:var(--accent)}
.route-steps .here,.route-steps button:hover {border-color:var(--accent);background:var(--accent-soft)}
</style>
