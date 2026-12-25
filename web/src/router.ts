import { createRouter, createWebHashHistory } from "vue-router";
import Projects from "./pages/Projects.vue";
import ProjectDashboard from "./pages/ProjectDashboard.vue";
import ServiceDetail from "./pages/ServiceDetail.vue";
import ProjectReport from "./pages/ProjectReport.vue";

// 层级：项目 → 服务。首页只有项目，进项目才看服务面板，再进服务看详情。
// hash 模式：hub 的 URL 根下还有 /<服务>/current/... 这些静态报告路径，history 模式会撞上
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", component: Projects },
    { path: "/settings", component: () => import("./pages/Settings.vue") },
    { path: "/projects/:name", component: ProjectDashboard, props: true },
    { path: "/projects/:name/report", component: ProjectReport, props: true },
    { path: "/unassigned", component: ProjectDashboard, props: { name: "__unassigned" } },
    { path: "/unassigned/report", component: ProjectReport, props: { name: "__unassigned" } },
    { path: "/services/:name", component: ServiceDetail, props: true },
    { path: "/insights/:project?/:tab(graph|apis|impact|cases|jobs)?", name: "insights",
      component: () => import("./pages/Insights.vue"), props: true },
  ],
});
