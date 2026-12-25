<script setup lang="ts">
import { computed, ref } from "vue";
import { useRoute } from "vue-router";
import type { Client, Point, Engine, Review, Scan } from "./api";
const props = defineProps<{ client:Client; scan:Scan; scanId:string; points:Point[]; engines:Engine[]; onError:(e:unknown)=>boolean }>();
const emit = defineEmits<{update:[]; trace:[point:Point]; impact:[]}>();
const route = useRoute();
const apiId = ref(String(route.query.api || ""));
const status = ref("");
const editing = ref("");
const draft = ref<Review>();
const busy = ref(false);
const labels = {pending:"待评审",accepted:"已采纳",rejected:"已驳回"};
const rows = computed(()=>props.points.filter(p=>(!apiId.value || p.apiId===apiId.value) && (!status.value || p.status===status.value)));
function start(p:Point) {
  editing.value=p.id;
  draft.value={title:p.title,steps:[...p.steps],expected:[...p.expected],status:p.status,revision:p.revision,comment:p.comment};
}
async function save(value:Point["status"]) {
  if (!draft.value) return;
  busy.value=true;
  try {
    await props.client.review(editing.value,{...draft.value,status:value});
    editing.value="";
    emit("update");
  } catch(err){ props.onError(err); }
  finally { busy.value=false; }
}
</script>
<template>
  <section class="card">
    <div class="ti-row">
      <el-select v-model="apiId" clearable placeholder="全部接口" style="width:260px">
        <el-option v-for="a in scan.apis" :key="a.id" :value="a.id" :label="a.method+' '+a.url"/>
      </el-select>
      <el-select v-model="status" clearable placeholder="全部状态" style="width:150px">
        <el-option v-for="(name,key) in labels" :key="key" :value="key" :label="name"/>
      </el-select>
      {{ rows.length }} 个测试点
      <span class="spacer"></span>
      <template v-if="!scan.stale">
        <a v-for="fmt in ['xlsx','html','md']" :key="fmt" :href="client.exportUrl(scanId,fmt)" download>
          {{ fmt==='xlsx' ? '全部已采纳 Excel' : '完整报告 '+fmt.toUpperCase() }}
        </a>
      </template>
    </div>
    <div v-if="!rows.length" class="empty">当前范围暂无测试点 <el-button @click="emit('impact')">查看新增影响</el-button></div>
    <article v-for="p in rows" :key="p.id" class="ti-case">
      <div class="ti-row">
        <el-tag>{{ p.priority }} · {{ p.category }}</el-tag>
        <strong>{{ p.title }}</strong>
        <span class="spacer"></span>{{ labels[p.status] }} · v{{ p.revision }}
        <el-button @click="emit('trace',p)">追溯调用路径</el-button>
        <el-button :disabled="scan.stale || busy" @click="start(p)">评审</el-button>
      </div>
      <p class="muted">{{ engines.find(e=>e.id===p.engine)?.label || p.engine }} · {{ scan.changes.find(c=>c.id===p.changeId)?.file }} · L{{ p.lines.join(', ') }}</p>
      <p>前置条件　{{ p.precondition }}</p>
      <template v-if="editing===p.id && draft">
        <el-input v-model="draft.title" placeholder="标题"/>
        <p>步骤</p><el-input v-for="(_,i) in draft.steps" :key="'s'+i" v-model="draft.steps[i]" type="textarea" autosize/>
        <p>预期</p><el-input v-for="(_,i) in draft.expected" :key="'e'+i" v-model="draft.expected[i]" type="textarea" autosize/>
        <p><el-input v-model="draft.comment" placeholder="评审意见"/></p>
        <el-button :disabled="busy" @click="editing=''">取消</el-button>
        <el-button v-for="(name,key) in labels" :key="key" :disabled="busy" :type="key==='accepted'?'primary':'default'" @click="save(key)">{{ key==='pending'?'存为待评审':name }}</el-button>
      </template>
      <template v-else>
        <ol><li v-for="(s,i) in p.steps" :key="i">{{ s }}</li></ol>
        <p v-for="(s,i) in p.expected" :key="i">预期　{{ s }}</p>
        <p v-if="p.needsConfirmation.length">待确认　{{ p.needsConfirmation.join('、') }}</p>
        <p v-if="p.comment">评审意见　{{ p.comment }}</p>
      </template>
    </article>
  </section>
</template>
