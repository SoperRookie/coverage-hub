<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { request } from "../api";

type Entry = { id:string; hasSecret?:boolean; secret?:string; clear?:boolean; services?:string[] };
type Engine = Entry & { kind:string; label:string; model?:string; baseUrl?:string; runnerId?:string };
type Options = { revision:number; engines:Engine[]; runners:Entry[] };
const props = defineProps<{services:string[]; onError:(error:unknown)=>boolean}>();
const data = ref<Options>();
const saving = ref(false);
const hubUrl = ref(window.location.origin);
const error = ref("");
const kinds: Record<string,string> = {openai:"OpenAI 兼容",ollama:"Ollama",codex:"Codex",claude:"Claude Code",cursor:"Cursor Agent"};
const direct = (kind:string) => kind === "openai" || kind === "ollama";
const endpoint = "/api/settings";
async function load() {
  data.value = (await request<{analysis:Options}>(endpoint)).analysis;
}
function fail(e:unknown) {
  if (!props.onError(e)) error.value = e instanceof Error ? e.message : String(e);
}
onMounted(() => load().catch(fail));
function payload({hasSecret, ...rest}:Entry) { return rest; }
async function save() {
  saving.value = true;
  error.value = "";
  const {revision, engines, runners} = data.value!;
  try {
    await request(endpoint+"/analysis", {method:"PUT", body:{
      revision, engines:engines.map(payload), runners:runners.map(payload)
    }});
    await load();
    ElMessage.success("已更新分析引擎，返回测试洞察选择引擎即可使用");
  } catch (e) { fail(e); }
  finally { saving.value=false; }
}

function download(id:string) {
  const engines = data.value!.engines.filter(e=>e.runnerId===id && !direct(e.kind)).map(({id,kind})=>({id,kind}));
  if (!/^https:\/\/[^\s]+|^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:[0-9]+)?$/.test(hubUrl.value)) {
    ElMessage.warning("请填写开发机可达的 HTTPS 地址或本机回环地址");
    return;
  }
  const body = { hub:hubUrl.value, runnerId:id, tokenEnv:"TI_RUNNER_TOKEN", pollSeconds:5, engines };
  // JSON 同时是合法的 YAML，避免把输入拼成可执行命令或 YAML 指令。
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(body,null,2)],{type:"application/yaml"}));
  link.download = "runner.yaml";
  link.click();
  URL.revokeObjectURL(link.href);
}
</script>

<template>
  <div v-if="data" class="analysis">
    <section class="card">
      <div class="head">
        <h2>分析引擎</h2>
        <el-button @click="data.engines.push({id:'',label:'',kind:'openai',services:[]})">添加引擎</el-button>
      </div>
      <p>默认使用内置规则。直连模型会收到所选接口的源码片段，智能体通过下方的本地执行器领取任务。</p>
      <el-form v-for="(e,i) in data.engines" :key="i" label-position="top">
        <div class="head">
          <strong>{{ e.label || '新引擎' }}</strong>
          <el-button text type="danger" @click="data.engines.splice(i,1)">移除</el-button>
        </div>
        <div class="grid">
          <el-form-item label="引擎类型">
            <el-select v-model="e.kind" @change="e.runnerId=''; e.secret=''; e.clear=true; e.hasSecret=false">
              <el-option v-for="(title,key) in kinds" :key="key" :value="key" :label="title" />
            </el-select>
          </el-form-item>
          <el-form-item label="引擎标识"><el-input v-model.trim="e.id" placeholder="team-ai" /></el-form-item>
          <el-form-item label="展示名称"><el-input v-model.trim="e.label" placeholder="团队模型" /></el-form-item>
        </div>
        <template v-if="direct(e.kind)">
          <el-form-item label="模型地址">
            <el-input v-model.trim="e.baseUrl" :placeholder="e.kind==='ollama'?'http://127.0.0.1:11434':'https://model.example.com/v1'" />
          </el-form-item>
          <div class="grid two">
            <el-form-item label="模型名称"><el-input v-model.trim="e.model" placeholder="填写提供方的模型 ID" /></el-form-item>
            <el-form-item label="API Key">
              <el-input v-model="e.secret" :disabled="e.clear && e.hasSecret" type="password" autocomplete="new-password" show-password
                :placeholder="e.hasSecret?'已配置，留空保留':'无需鉴权可留空'" />
              <el-checkbox v-if="e.hasSecret" v-model="e.clear">清除已有密钥</el-checkbox>
            </el-form-item>
          </div>
        </template>
        <el-form-item v-else label="执行器">
          <el-select v-model="e.runnerId" placeholder="在下方添加执行器后选择">
            <el-option v-for="r in data.runners" :key="r.id" :value="r.id" :label="r.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="允许分析的服务">
          <el-select v-model="e.services" :disabled="e.services==null" multiple filterable placeholder="请选服务，跨服务分析需包含调用双方">
            <el-option v-for="s in services" :key="s" :value="s" />
          </el-select>
          <el-checkbox :model-value="e.services == null" @change="v => e.services=v?undefined:[]">允许所有服务（含以后登记的服务）</el-checkbox>
        </el-form-item>
      </el-form>
    </section>
    <section class="card">
      <div class="head">
        <h2>本地执行器</h2>
        <el-button @click="data.runners.push({id:'',services:[]})">添加执行器</el-button>
      </div>
      <p>每台开发机使用独立标识和专用令牌。仅勾选这台机器有权限处理的服务。</p>
      <el-form v-for="(r,i) in data.runners" :key="i" label-position="top">
        <div class="head">
          <strong>{{ r.id || '新执行器' }}</strong>
          <el-button text type="danger" @click="data.runners.splice(i,1)">移除</el-button>
        </div>
        <div class="grid two">
          <el-form-item label="执行器标识"><el-input v-model.trim="r.id" placeholder="dev-mac" /></el-form-item>
          <el-form-item label="专用令牌">
            <el-input type="password" show-password autocomplete="new-password" v-model="r.secret"
                      :placeholder="r.hasSecret?'已配置，留空保留':'设置与本地 TI_RUNNER_TOKEN 相同的值'" />
          </el-form-item>
        </div>
        <el-form-item label="授权服务">
          <el-select multiple filterable v-model="r.services"><el-option v-for="s in services" :key="s" :value="s" /></el-select>
        </el-form-item>
        <details>
          <summary>在开发机上启动</summary>
          <p>先保存，并确保 Hub 使用 HTTPS 或本机回环地址。下载的配置只包含执行器与引擎标识，令牌由开发机注入。</p>
          <el-form-item label="开发机可访问的 Hub 地址">
            <el-input v-model.trim="hubUrl" placeholder="https://hub.example.com" />
          </el-form-item>
          <el-button size="small" :disabled="!r.id || !data.engines.some(e=>e.runnerId===r.id)" @click="download(r.id)">下载 runner.yaml</el-button>
          <pre>read -rs TI_RUNNER_TOKEN
export TI_RUNNER_TOKEN
python -m covhub.insights.runner --config runner.yaml --check
python -m covhub.insights.runner --config runner.yaml</pre>
        </details>
      </el-form>
    </section>
    <div class="save-bar">
      <span v-if="error" role="alert">{{error}}</span>
      <el-button type="primary" :loading="saving" @click="save">保存模型与智能体</el-button>
    </div>
  </div>
  <el-alert v-else-if="error" type="error" :title="error" :closable="false" />
</template>

<style scoped>
.analysis {display:grid;gap:16px;max-width:870px}
.card {padding:22px}
.head,.save-bar {display:flex;align-items:center;justify-content:space-between;gap:12px}
h2 {font-size:17px;margin:0}
p {font-size:13px;color:var(--ink-2);line-height:1.7}
form {border-top:1px solid var(--line);margin-top:16px;padding-top:15px}
form .head {margin-bottom:14px}
.grid {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0 14px}
.grid.two {grid-template-columns:repeat(2,minmax(0,1fr))}
.save-bar {position:sticky;bottom:8px;background:var(--surface);padding:14px;border:1px solid var(--line);border-radius:10px;z-index:2;justify-content:flex-end}
.save-bar span {color:var(--el-color-danger);font-size:13px}
summary {cursor:pointer;color:var(--accent);font-size:13px}
pre {overflow:auto;background:var(--surface-2);padding:10px}
@media(max-width:750px){.grid,.grid.two{grid-template-columns:1fr}}
</style>
