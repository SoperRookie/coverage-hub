<script setup lang="ts">
import { computed } from "vue";
import type { Workspace } from "./api";

const props = defineProps<{ workspace:Workspace; service:string; loading:boolean }>();
defineEmits<{close:[]; refresh:[]}>();
const status = computed(() => props.workspace.gitSource?.state);
const synced = computed(() => props.workspace.versions.filter(v => v.commit));
const example = computed(() => [
  "// checkout 后记录本次构建的提交",
  "env.SOURCE_SHA = sh(script: 'git rev-parse --verify HEAD', returnStdout: true).trim()",
  "",
  "// 构建成功后，在 Jenkins 的 script 中通知 Hub",
  "covhub.syncSources(",
  "    service: " + JSON.stringify(props.service).replaceAll('$', '\\$') + ",",
  "    version: env.REVISION,",
  "    commit: env.SOURCE_SHA,",
  "    tokenCredentialsId: env.COVHUB_TOKEN_ID",
  ")"
].join("\n"));
</script>

<template>
  <el-dialog :model-value="true" title="Jenkins 源码同步" width="min(680px,94vw)" @close="$emit('close')">
    <div class="ti-row">
      <strong>{{ service }}</strong>
      <el-tag v-if="status==='bound'" type="success">已绑定仓库</el-tag>
      <el-tag v-else type="warning">{{ status==='invalid' ? '绑定配置有误' : status==='unbound' ? '未绑定仓库' : '绑定状态未知' }}</el-tag>
      <span v-if="status==='bound'">{{ workspace.gitSource?.subdir || '仓库根目录' }}</span>
      <span class="spacer"></span>
      <el-button size="small" :loading="loading" @click="$emit('refresh')">刷新版本</el-button>
    </div>
    <p v-if="status!=='bound'" class="notice">请到 <router-link :to="{path:'/settings',query:{service}}">系统设置 → 服务仓库</router-link> 绑定 {{ service }} 并测试只读权限。</p>
    <p>Jenkins 发送服务名、版本和完整提交 SHA。Hub 首次克隆仓库，后续增量拉取。每个版本对应一份固定的源码快照。</p>
    <div class="ti-row"><b>已同步版本 · {{ synced.length }}</b></div>
    <div v-if="synced.length" class="git-list">
      <div v-for="v in synced" :key="v.version">
        <b>{{ v.version }}</b><code :title="v.commit">{{ v.commit?.slice(0,12) }}</code>
        <span>{{ v.files }} 个文件</span><time>{{ v.uploadedAt }}</time>
      </div>
    </div>
    <p v-else class="muted">还没有收到成功的构建通知。构建完成后，点击刷新版本。</p>
    <details :open="!synced.length">
      <summary>Jenkins 共享库调用示例</summary>
      <pre>{{ example }}</pre>
      <p>版本号与覆盖率报告、发版版本保持一致。通知接口为 <code>POST /api/sync-sources</code>。</p>
    </details>
    <template #footer><el-button @click="$emit('close')">关闭</el-button></template>
  </el-dialog>
</template>

<style scoped>
p {line-height:1.75;margin:14px 0}
.git-list {max-height:32vh;overflow:auto;margin:10px 0 16px}
.git-list>div {display:flex;align-items:center;flex-wrap:wrap;gap:6px 14px;border-bottom:1px solid var(--line);padding:10px 0;font-size:13px}
.git-list b {flex:1 1 110px;overflow-wrap:anywhere}
.git-list code {color:var(--accent)}
time,.git-list span {font-size:12px;color:var(--ink-2)}
summary {cursor:pointer;color:var(--accent);padding-top:6px}
pre {background:var(--surface-2);padding:14px;overflow:auto;line-height:1.7;border-radius:7px;font-size:12px}
</style>
