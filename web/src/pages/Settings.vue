<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import "element-plus/es/components/message/style/css";
import { api, request, type Project } from "../api";
import { invalidate } from "../store";
import PageHeader from "../components/PageHeader.vue";
import ProjectDialog from "../components/ProjectDialog.vue";
import AnalysisSettings from "../components/AnalysisSettings.vue";

type Source = {
  project: string | null; name: string; url: string; subdir: string; username: string;
  hasSecret: boolean; revision: number; secret?: string; clear?: boolean;
};
type General = { enabled: boolean; address: string; port: number | null; interval: number; revision: number };
type Options = { services: Source[]; general: General };
const props = defineProps<{ onError: (err: unknown) => boolean }>();
const locationOrigin = window.location.origin;
const route = useRoute();
const router = useRouter();
const tab = computed(() => String(route.query.tab || "sources"));
const settings = ref<Options>();
const projects = ref<Project[]>([]);
const projectOpen = ref(false);
const serviceOpen = ref(false);
const serviceName = ref("");
const project = ref(String(route.query.project || ""));
const pending = ref(false);
const message = ref("");
const selected = ref(String(route.query.service || ""));
const source = ref<Source>();
const keyword = ref("");
const rows = computed(() => settings.value?.services.filter(s =>
  [s.project, s.name, s.url].join(" ").toLowerCase().includes(keyword.value.trim().toLowerCase())) ?? []);
const labels = computed(() => Object.fromEntries(projects.value.map(p => [p.name, p.title || p.name])));
const dirty = computed(() => {
  const row = source.value;
  const prev = settings.value?.services.find(s => s.name === row?.name);
  return row && prev && (row.url !== prev.url || row.subdir !== prev.subdir ||
    row.username !== prev.username || !!row.secret || !!row.clear);
});

const pipeline = computed(() => {
  const name = source.value?.name || "";
  const target = new URL("/api/sync-sources", locationOrigin);
  target.searchParams.set("service", name);
  return [
    "stage('通知 Hub 同步源码') {",
    "  steps {",
    "    withCredentials([string(credentialsId: 'covhub-token', variable: 'COVHUB_TOKEN')]) {",
    "      sh '''",
    "        set +x",
    "        set -eu",
    "        SHA=$(git rev-parse --verify HEAD)",
    '        VERSION="build-$BUILD_NUMBER"',
    '        curl -fsS --max-time 600 -X POST -H "X-Covhub-Token: $COVHUB_TOKEN" ' +
      '"'+target.href+'&version=$VERSION&commit=$SHA"',
    "      '''",
    "    }",
    "  }",
    "}"
  ].join("\n");
});

async function copyStage() {
  try {
    await navigator.clipboard.writeText(pipeline.value);
    ElMessage.success("已复制构建步骤");
  } catch {
    const box = document.querySelector<HTMLTextAreaElement>("#jenkins-stage");
    box?.select();
    ElMessage.info("请按 Ctrl+C 或 ⌘C 复制选中的内容");
  }
}

async function run(task: () => Promise<void>) {
  if (pending.value) return;
  pending.value = true;
  message.value = "";
  try { await task(); }
  catch (e) { if (!props.onError(e)) message.value = e instanceof Error ? e.message : String(e); }
  finally { pending.value = false; }
}
async function load() {
  const [data, list] = await Promise.all([request<Options>("/api/settings"), api.projects()]);
  settings.value = data;
  projects.value = list.projects;
  if (!project.value) project.value = projects.value[0]?.name || "";
  choose(data.services.find(s => s.name === selected.value) || data.services[0]);
}
function choose(row?: Source) {
  message.value = "";
  selected.value = row?.name || "";
  source.value = row && { ...row };
}
onMounted(() => run(load));

function projectCreated(name: string) {
  project.value = name;
  run(async () => { await load(); serviceOpen.value = true; });
}
function addService() {
  run(async () => {
    const name = serviceName.value.trim();
    await request("/api/services", { method: "POST", body: { name, project: project.value, channel: "push" } });
    invalidate();
    selected.value = name;
    serviceOpen.value = false;
    serviceName.value = keyword.value = "";
    await load();
    ElMessage.success("服务已登记，请填写仓库地址");
  });
}
function repoPath(name: string) { return "/api/settings/sources/" + encodeURIComponent(name); }
function saveSource(unbind = false) {
  const row = source.value!;
  run(async () => {
    const { revision, url, subdir, username, secret, clear } = row;
    await request(repoPath(row.name), { method: "PUT", body: unbind ?
      { revision, url: "" } : { revision, url, subdir, username, secret, clear } });
    const data = await request<Options>("/api/settings");
    settings.value!.services = data.services;
    choose(data.services.find(s => s.name === row.name));
    ElMessage.success(unbind ? "已解除绑定，历史版本仍可查看" : "仓库已保存");
  });
}
function test() {
  run(async () => {
    await request(repoPath(selected.value) + "/test", { method: "POST" });
    ElMessage.success("Hub 已读取远端 HEAD，可以通知 Jenkins 构建");
  });
}
function saveGeneral() {
  run(async () => {
    const { address, enabled, interval, revision } = settings.value!.general;
    await request("/api/settings/general", { method: "PUT", body: { address, enabled, interval, revision } });
    settings.value!.general = (await request<Options>("/api/settings")).general;
    ElMessage.success("平台选项已保存");
  });
}
</script>

<template>
  <PageHeader title="系统设置">
    <template #meta>管理服务源码、测试分析和运行覆盖率采集</template>
    <template #actions v-if="tab === 'sources' && settings">
      <el-button @click="projectOpen=true">新建项目</el-button>
      <el-button type="primary" @click="serviceOpen=true" :disabled="!projects.length">登记服务</el-button>
    </template>
  </PageHeader>
  <el-alert v-if="message" type="error" :closable="false" :title="message" />
  <div v-if="settings" class="settings-body">
    <el-tabs :model-value="tab" @update:model-value="v => router.replace({path:'/settings',query:{tab:v}})">
      <el-tab-pane label="服务仓库" name="sources">
        <div v-if="!source" class="card empty">
          <b>{{ projects.length ? '登记第一个服务' : '先建项目，再接入服务' }}</b>
          <p>把有调用关系的服务归到同一项目，构建后即可扫描项目调用图。</p>
          <el-button type="primary" @click="projects.length ? serviceOpen=true : projectOpen=true">
            {{ projects.length ? '登记服务' : '新建项目' }}
          </el-button>
        </div>
        <div v-else class="source-grid">
          <aside class="card picker">
            <el-input v-model="keyword" clearable placeholder="搜索服务、项目或仓库" />
            <div class="service-list">
              <button v-for="s in rows" :key="s.name" :class="{ selected: selected===s.name }"
                      :disabled="pending" @click="choose(s)">
                <strong>{{ s.name }}</strong><small>{{ s.url ? '已绑定' : '待绑定' }}</small>
                <span>{{ labels[s.project || ''] || s.project || '未分组' }}</span>
              </button>
              <p v-if="!rows.length" class="muted">没有匹配的服务</p>
            </div>
          </aside>
          <section class="card">
            <h2>{{ source.name }}</h2>
            <p>Jenkins 发送版本和提交号后，Hub 按此地址拉取代码。</p>
            <el-form label-position="top" @submit.prevent>
              <el-form-item label="Git 仓库地址" required>
                <el-input v-model.trim="source.url" placeholder="https://git.example.com/shop/pay.git" />
              </el-form-item>
              <el-form-item label="服务子目录">
                <el-input v-model.trim="source.subdir" placeholder="单服务仓库留空，同仓多服务可填 modules/pay" />
              </el-form-item>
              <template v-if="source.url.startsWith('https://')">
                <el-form-item label="Git 用户名">
                  <el-input v-model.trim="source.username" autocomplete="off" placeholder="私有仓库的只读账号" />
                </el-form-item>
                <el-form-item label="访问令牌">
                  <el-input type="password" show-password v-model="source.secret" autocomplete="new-password"
                    :disabled="source.clear" :placeholder="source.hasSecret ? '已保存，留空保留原令牌' : '公开仓库可留空'" />
                  <el-checkbox v-if="source.hasSecret" v-model="source.clear">清除原令牌</el-checkbox>
                </el-form-item>
              </template>
              <p v-else-if="source.url">SSH 使用 Hub 主机已授权的部署密钥。也可用 HTTPS 地址填写只读令牌。</p>
              <el-checkbox v-if="source.hasSecret && !source.url.startsWith('https://')" v-model="source.clear">
                清除原 HTTPS 令牌
              </el-checkbox>
              <div class="actions">
                <el-button type="primary" :loading="pending" :disabled="!source.url || !dirty" @click="saveSource()">保存绑定</el-button>
                <el-button :disabled="pending || dirty || !source.url" @click="test">测试连接</el-button>
                <el-popconfirm v-if="settings.services.find(s=>s.name===selected)?.url"
                    title="解除仓库绑定并移除已保存的访问令牌？" @confirm="saveSource(true)">
                  <template #reference><el-button text type="danger" :disabled="pending">解除绑定</el-button></template>
                </el-popconfirm>
              </div>
            </el-form>
            <div v-if="source.url && !dirty" class="notification">
              <strong>Jenkins 构建通知</strong>
              <p>在 Jenkins 添加 ID 为 covhub-token 的文本凭据。将下方步骤放在构建成功之后，确认构建节点能访问当前看板地址。</p>
              <textarea id="jenkins-stage" aria-label="Jenkins 流水线片段" readonly :value="pipeline" rows="7" />
              <el-button size="small" @click="copyStage">复制 Jenkins 步骤</el-button>
            </div>
          </section>
        </div>
      </el-tab-pane>
      <el-tab-pane label="模型与智能体" name="analysis" lazy>
        <AnalysisSettings :services="settings.services.map(s=>s.name)" :on-error="onError" />
      </el-tab-pane>
      <el-tab-pane label="平台选项" name="general">
        <section class="card options">
          <h2>测试洞察</h2>
          <el-switch v-model="settings.general.enabled" active-text="开启 API 调用图、变更分析和测试点生成" />
          <h2>运行覆盖率采集</h2>
          <p>仅做源码分析时可跳过。更改地址后，请重新获取启动参数并重启业务 JVM。</p>
          <el-form label-position="top">
            <el-form-item label="业务 JVM 可访问的 Hub 地址">
              <el-input v-model.trim="settings.general.address" placeholder="填写内网 IP 或域名">
                <template #append>{{ settings.general.port ? 'TCP ' + settings.general.port : '采集端口未启用' }}</template>
              </el-input>
            </el-form-item>
            <el-form-item label="轮询间隔（秒，下一轮生效）">
              <el-input-number v-model="settings.general.interval" :min="10" :max="86400" />
            </el-form-item>
          </el-form>
          <el-button type="primary" :loading="pending" @click="saveGeneral">保存平台选项</el-button>
        </section>
      </el-tab-pane>
    </el-tabs>
  </div>
  <ProjectDialog v-model="projectOpen" :editing="null" :on-error="onError" @saved="projectCreated" />
  <el-dialog v-model="serviceOpen" title="登记服务" width="min(440px,94vw)">
    <el-form label-position="top" @submit.prevent="addService">
      <el-form-item label="所属项目">
        <el-select v-model="project">
          <el-option v-for="p in projects" :key="p.name" :label="p.title || p.name" :value="p.name" />
        </el-select>
      </el-form-item>
      <el-form-item label="服务名" required>
        <el-input v-model.trim="serviceName" placeholder="建议与 Feign 调用的服务名一致" />
      </el-form-item>
      <p>默认使用主动上报通道。只做静态分析可直接绑定仓库。</p>
    </el-form>
    <template #footer>
      <el-button @click="serviceOpen=false">取消</el-button>
      <el-button type="primary" :loading="pending" :disabled="!serviceName || !project" @click="addService">登记并配置仓库</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.settings-body {max-width:1100px}
.source-grid {display:grid;grid-template-columns:minmax(220px, 30%) minmax(0,1fr);gap:18px;align-items:start}
.card {padding:22px}
.picker {padding:12px}
.service-list {margin-top:12px;max-height:60vh;overflow:auto}
.service-list button {display:grid;grid-template-columns:minmax(0,1fr) auto;gap:5px 12px;align-items:center;
  text-align:left;background:transparent;border:1px solid transparent;border-radius:7px;padding:12px;width:100%;color:var(--ink);cursor:pointer}
.service-list button:hover {background:var(--hover)}
.service-list button.selected {background:var(--accent-soft);color:var(--accent)}
.service-list span,.service-list small {color:var(--ink-2);font-size:12px}
.service-list strong {overflow-wrap:anywhere;font-size:14px}
.options {max-width:740px}
h2 {font-size:17px;margin:0 0 10px}
h2:not(:first-child) {margin-top:26px;border-top:1px solid var(--line);padding-top:22px}
p {font-size:13px;color:var(--ink-2);line-height:1.7;margin:6px 0 18px}
.notification {border-top:1px solid var(--line);margin-top:24px;padding-top:20px;font-size:14px}
textarea {display:block;box-sizing:border-box;width:100%;font:12px/1.6 monospace;color:var(--text);white-space:pre;
  background:var(--surface-2);padding:12px;margin-bottom:10px;border:1px solid var(--line);border-radius:6px;resize:vertical}
@media(max-width:780px){.source-grid{grid-template-columns:1fr}.service-list{max-height:180px}}
</style>
