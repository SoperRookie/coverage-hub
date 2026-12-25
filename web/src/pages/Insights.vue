<script setup lang="ts">
import { computed, inject, onMounted, shallowRef, watch } from "vue";
import { useRoute } from "vue-router";
import type { Overview } from "../api";
import type { Nav } from "../App.vue";
import { loadSnapshot } from "../store";
import PageHeader from "../components/PageHeader.vue";
import ServiceGraph from "../insights/ServiceGraph.vue";
import InsightWorkspace from "../insights/Workspace.vue";
import "../insights/insights.css";

const props = defineProps<{ project?: string; tab?: string; onError: (err: unknown) => boolean }>();
const route = useRoute();
const nav = inject<Nav>("nav")!;
watch(() => props.project, (project) => { nav.project = project || ""; }, { immediate: true });
const overview = shallowRef<Overview>();
const failed = shallowRef(false);
async function load() {
  failed.value = false;
  try { overview.value = (await loadSnapshot()).overview; }
  catch (err) { failed.value = true; props.onError(err); }
}
onMounted(load);

const projects = computed(() => {
  if (!overview.value) return [];
  const { projects, unassigned } = overview.value;
  const entries = projects.map(({ name, title, services }) => ({ name, label: title || name, services }));
  if (unassigned.length) entries.push({ name: "__unassigned", label: "未分组服务", services: unassigned });
  return entries;
});
const current = computed(() => projects.value.find(p => p.name === props.project));
const service = computed(() => {
  const rows = current.value?.services || [];
  if (route.query.service) return rows.find(s => s.name === route.query.service);
  return rows.find(s => s.diff?.origin === "sources") || rows[0];
});
</script>

<template>
  <div class="ti">
    <ServiceGraph v-if="current && current.services.length && current.name!=='__unassigned' &&
                          (tab==='graph' || (!tab && !route.query.service))"
                  :key="current.name" :project="current" :on-error="onError" />
    <InsightWorkspace v-else-if="service && current" :key="JSON.stringify([current.name, service.name])"
                      :project="current" :service="service" :tab="tab" :on-error="onError" />
    <template v-else>
      <PageHeader title="测试洞察" :crumbs="[{label:'项目总览', to:'/'}, {label:'TestInsight'}]">
        <template #meta>选择项目，查看服务调用图和 API 调用路径，分析版本变更并生成测试点。</template>
      </PageHeader>
      <div v-if="failed" class="card empty"><b>项目加载失败</b><el-button @click="load">重新加载</el-button></div>
      <div v-else-if="!overview" class="card empty">正在读取项目…</div>
      <div v-else-if="!projects.length" class="card empty">
        <b>还没有可分析的服务</b>请前往 <router-link to="/settings">系统设置 → 服务仓库</router-link> 创建项目并绑定服务。
      </div>
      <template v-else>
        <div v-if="project" class="notice">
          {{ !current ? "找不到该项目。" : !current.services.length ? "项目下还没有服务。" : "该服务不属于当前项目，请重新选择。" }}
        </div>
        <div class="ti-projects">
          <div v-for="p in projects" :key="p.name" class="card">
            <div class="card-head"><h2>{{ p.label }}</h2><span class="hint">{{ p.services.length }} 个服务</span></div>
            <div class="card-body">
              <div class="sub">{{ p.services.slice(0, 3).map(s => s.name).join(" · ") || "暂未关联服务" }}{{ p.services.length > 3 ? " …" : "" }}</div>
              <div class="ti-row">
                <span class="muted">{{ p.services.filter(s => s.diff).length }} 个服务有增量记录</span>
                <span class="spacer"></span>
                <router-link v-if="p.services.length" :to="'/insights/' + encodeURIComponent(p.name)">{{ p.name==='__unassigned' ? '进入分析' : '服务调用图' }} →</router-link>
                <router-link v-else :to="'/projects/' + encodeURIComponent(p.name)">管理服务 →</router-link>
              </div>
            </div>
          </div>
        </div>
      </template>
    </template>
  </div>
</template>
