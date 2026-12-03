<template>
  <div class="page-shell" v-loading="loading">
    <div class="page-heading"><h1>识别录入</h1><div class="page-actions">
      <el-button @click="load">刷新</el-button><el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
    </div></div>
    <section class="surface business-controls" v-if="draft">
      <label>报告上传 <el-switch v-model="draft.report_enabled" @change="saveReportSwitch" /></label>
      <label>识别录入 <el-switch v-model="draft.enabled" @change="saveRecognitionSwitch" /></label>
      <label>摄像头预览 <el-switch v-model="draft.preview_enabled" @change="savePreviewSwitch" /></label>
      <el-tag :type="status.phase === 'exception' ? 'danger' : 'success'">{{ phaseNames[status.phase] || '正在启动' }}</el-tag>
      <span>{{ reasonText }}</span>
    </section>
    <el-tabs v-if="draft" v-model="tab">
      <el-tab-pane label="画面与流程" name="live">
        <section class="surface live-grid">
          <CameraPreview :rotation="draft.preview_rotation" :live="status" :active="tab === 'live'" :enabled="draft.preview_enabled" />
          <div>
            <h2>本次识别结果</h2><p>识别通过后，按设备上的 Enter 开始填写。</p>
            <p>青色为实时纸张边界；黄色为本次实际 OCR 区域；粉色为本次 OCR 文字框。</p>
            <el-table :data="resultRows" empty-text="暂无识别结果"><el-table-column prop="name" label="字段" />
              <el-table-column prop="value" label="识别值" /><el-table-column prop="score" label="置信度" width="100" /></el-table>
            <p v-if="status.phase === 'waiting_entry'">等待 Enter 确认；取走申请单后取消本次结果。</p>
            <p v-if="status.reason === 'entry_actions_not_configured'">请先配置填写位置和录入动作。</p>
          </div>
        </section>
        <el-form label-position="top" :disabled="busy" class="surface">
          <div class="settings-grid">
            <el-form-item label="识别方式"><el-select v-model="draft.mode"><el-option label="自动：纸张稳定后识别" value="auto" /><el-option label="手动：按 Enter 检测纸张并识别" value="manual" /></el-select></el-form-item>
            <el-form-item label="取走确认时间（秒）"><el-input-number v-model="draft.removal_seconds" :min="0.1" :max="5" :step="0.1" /></el-form-item>
            <el-form-item label="预览旋转"><el-select v-model="draft.preview_rotation"><el-option v-for="r in rotations" :key="r" :label="`${r}°`" :value="r" /></el-select></el-form-item>
            <el-form-item label="小屏方向（顺时针）"><el-select v-model="draft.display_rotation"><el-option label="横屏 270°（原方向顺时针 90°）" :value="270" /><el-option label="横屏 90°" :value="90" /><el-option label="竖屏 0°" :value="0" /><el-option label="竖屏 180°" :value="180" /></el-select></el-form-item>
          </div>
          <p>自动和手动模式都在识别成功后等待再次按 Enter。填写开始后，会继续完成本次填写。</p>
          <p>小屏采用黑底白字和彩色状态，主区域显示识别与录入步骤，底部显示报告业务状态；识别开关关闭时，已开始的填写仍会完成。</p>
        </el-form>
      </el-tab-pane>
      <el-tab-pane label="纸张与字段" name="fields">
        <section class="surface"><div class="profile-row">
          <el-select v-model="draft.active_profile" :disabled="busy"><el-option v-for="p in draft.profiles" :key="p.id" :label="p.name" :value="p.id" /></el-select>
          <el-button :disabled="busy" @click="addProfile">新增配置</el-button>
          <el-button :disabled="busy || draft.profiles.length === 1" type="danger" plain @click="deleteProfile">删除当前配置</el-button>
        </div>
        <el-form label-position="top" :disabled="busy"><div class="settings-grid">
          <el-form-item label="配置名称"><el-input v-model="profile.name" maxlength="80" /></el-form-item>
          <el-form-item label="OCR 旋转"><el-select v-model="profile.ocr_rotation"><el-option v-for="r in rotations" :key="r" :label="`${r}°`" :value="r" /></el-select></el-form-item>
          <el-form-item label="拉正纸张长边（像素）"><el-input-number v-model="profile.document_long_side" :min="256" :max="8192" :step="128" /></el-form-item>
        </div><h3>拉正纸张上的相对识别区域</h3><p>左、上、右、下均为 0–1，相对于拉正并旋转后的纸张。</p>
        <div class="settings-grid"><el-form-item v-for="(label, key) in regionLabels" :key="key" :label="label">
          <el-input-number v-model="profile.region[key]" :min="0" :max="1" :step="0.01" :precision="2" />
        </el-form-item></div></el-form></section>
        <section class="surface"><div class="section-title"><h2>OCR 字段</h2><el-button :disabled="busy" @click="addField">新增字段</el-button></div>
          <el-table :data="profile.fields" class="field-table">
            <el-table-column label="启用" width="70"><template #default="{ row }"><el-switch v-model="row.enabled" :disabled="busy" /></template></el-table-column>
            <el-table-column label="字段标识" min-width="140"><template #default="{ row }"><el-input v-model="row.field_key" :disabled="busy" /></template></el-table-column>
            <el-table-column label="名称" min-width="120"><template #default="{ row }"><el-input v-model="row.label" :disabled="busy" /></template></el-table-column>
            <el-table-column label="标签关键词" min-width="200"><template #default="{ row }"><el-select v-model="row.label_aliases" multiple filterable allow-create default-first-option :disabled="busy" /></template></el-table-column>
            <el-table-column label="取值位置" min-width="150"><template #default="{ row }"><el-select v-model="row.position" :disabled="busy"><el-option label="标签右侧" value="right" /><el-option label="标签下方" value="below" /><el-option label="先右侧后下方" value="right_then_below" /><el-option label="指定相对区域" value="fixed_roi" /></el-select></template></el-table-column>
            <el-table-column label="字符类型" min-width="130"><template #default="{ row }"><el-select v-model="row.char_type" :disabled="busy"><el-option v-for="(label, key) in charTypes" :key="key" :label="label" :value="key" /></el-select></template></el-table-column>
            <el-table-column label="长度（0 不限）" width="140"><template #default="{ row }"><el-input-number v-model="row.fixed_length" :disabled="busy" :min="0" :max="256" controls-position="right" /></template></el-table-column>
            <el-table-column label="必填" width="70"><template #default="{ row }"><el-switch v-model="row.required" :disabled="busy" /></template></el-table-column>
            <el-table-column type="expand"><template #default="{ row }"><div class="settings-grid field-details">
              <el-form-item label="最低置信度"><el-input-number v-model="row.min_ocr_score" :disabled="busy" :min="0" :max="1" :step="0.05" /></el-form-item>
              <el-form-item label="最大取值距离（相对距离）"><el-input-number v-model="row.max_distance" :disabled="busy" :min="0" :max="1" :step="0.01" /></el-form-item>
              <el-form-item label="最短长度"><el-input-number v-model="row.min_length" :disabled="busy" :min="0" :max="4096" /></el-form-item>
              <el-form-item label="最长长度"><el-input-number v-model="row.max_length" :disabled="busy" :min="1" :max="4096" /></el-form-item>
              <el-form-item label="格式正则表达式"><el-input v-model="row.regex" :disabled="busy" placeholder="留空不限制" /></el-form-item>
              <el-form-item v-if="row.position === 'fixed_roi'" label="字段区域：左、上、右、下"><div class="coordinates"><el-input-number v-for="(_, i) in row.roi" :key="i" v-model="row.roi[i]" :disabled="busy" :min="0" :max="1" :step="0.01" /></div></el-form-item>
            </div></template></el-table-column>
            <el-table-column width="80"><template #default="{ $index }"><el-button link type="danger" :disabled="busy" @click="profile.fields.splice($index, 1)">删除</el-button></template></el-table-column>
          </el-table>
        </section>
        <section class="surface"><div class="section-title"><h2>派生字段</h2><div style="display:flex;gap:8px;flex-wrap:wrap;"><el-button :disabled="busy" @click="ensureNameSplitDerived">恢复姓/名拆分</el-button><el-button :disabled="busy" @click="addDerived">新增派生字段</el-button></div></div>
          <el-table :data="profile.derived_fields" empty-text="未配置派生字段">
            <el-table-column label="启用" width="70"><template #default="{ row }"><el-switch v-model="row.enabled" :disabled="busy" /></template></el-table-column>
            <el-table-column label="字段标识"><template #default="{ row }"><el-input v-model="row.field_key" :disabled="busy" /></template></el-table-column>
            <el-table-column label="显示名称"><template #default="{ row }"><el-input v-model="row.label" :disabled="busy" /></template></el-table-column>
            <el-table-column label="来源字段"><template #default="{ row, $index }"><el-select v-model="row.source" :disabled="busy"><el-option v-for="f in derivedSources($index)" :key="f.field_key" :value="f.field_key" :label="f.label || f.field_key" /></el-select></template></el-table-column>
            <el-table-column label="派生方法"><template #default="{ row }"><el-select v-model="row.operation" :disabled="busy"><el-option v-for="(label, key) in derivedTypes" :key="key" :label="label" :value="key" /></el-select></template></el-table-column>
            <el-table-column label="必填" width="70"><template #default="{ row }"><el-switch v-model="row.required" :disabled="busy" /></template></el-table-column>
            <el-table-column width="80"><template #default="{ $index }"><el-button link type="danger" :disabled="busy" @click="profile.derived_fields.splice($index, 1)">删除</el-button></template></el-table-column>
          </el-table>
        </section>
      </el-tab-pane>
      <el-tab-pane label="填写动作" name="actions">
        <section class="surface"><h2>填写动作 · {{ profile.name }}</h2><p>按列表顺序执行。字段值来自本次 OCR，未识别到的选填字段会跳过。只配置填写和页面定位，不添加保存或提交动作。</p><p>转拼音只改变填写内容，不改变识别结果。录入字母前会确认 Caps Lock 已开启，保留大小写，完成后恢复原来的 Caps Lock 状态。</p>
          <el-form label-position="top" :disabled="busy"><div class="settings-grid">
            <el-form-item label="电脑屏幕宽度"><el-input-number v-model="draft.hid.screen_width" :min="1" :max="16384" /></el-form-item>
            <el-form-item label="电脑屏幕高度"><el-input-number v-model="draft.hid.screen_height" :min="1" :max="16384" /></el-form-item>
            <el-form-item label="动作默认间隔（毫秒）"><el-input-number v-model="draft.hid.action_delay_ms" :min="0" :max="10000" /></el-form-item>
            <el-form-item label="开始等待（毫秒）"><el-input-number v-model="draft.hid.start_delay_ms" :min="0" :max="10000" /></el-form-item>
          </div></el-form>
          <el-button :disabled="busy" @click="profile.actions.push({ type: 'input_field', field: profile.fields[0]?.field_key || '', x: 0, y: 0, delay_after_ms: 150 })">新增动作</el-button>
          <div v-for="(action, index) in profile.actions" :key="index" class="action-row">
            <span>{{ index + 1 }}</span><el-select v-model="action.type" :disabled="busy" @change="normalizeAction(action)"><el-option v-for="(label, key) in actionTypes" :key="key" :label="label" :value="key" /></el-select>
            <el-select v-if="['input_field','condition'].includes(action.type)" v-model="action.field" :disabled="busy"><el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" /></el-select>
            <template v-if="['click','double_click','input_field'].includes(action.type)"><el-input-number v-model="action.x" :disabled="busy" :min="0" :max="draft.hid.screen_width - 1" aria-label="X 坐标" /><el-input-number v-model="action.y" :disabled="busy" :min="0" :max="draft.hid.screen_height - 1" aria-label="Y 坐标" /></template>
            <template v-if="action.type === 'input_field'">
              <el-button :disabled="busy" @click="openCoordinates(action)">录入坐标确定</el-button>
              <el-checkbox :model-value="action.convert_to_pinyin ?? false" :disabled="busy" @update:model-value="action.convert_to_pinyin = $event">转拼音后录入</el-checkbox>
              <el-select v-if="action.convert_to_pinyin" class="pinyin-spacing" :model-value="action.pinyin_spacing ?? 'joined'" :disabled="busy" aria-label="拼音空格规则" @update:model-value="action.pinyin_spacing = $event">
                <el-option label="音节连写：zhangsan" value="joined" />
                <el-option label="音节间空格：zhang san" value="syllables" />
              </el-select>
            </template>
            <el-input v-if="['key','hotkey'].includes(action.type)" v-model="action.key" :disabled="busy" placeholder="按键，例如 tab" />
            <el-select v-if="action.type === 'hotkey'" v-model="action.modifiers" multiple :disabled="busy"><el-option v-for="m in ['ctrl','shift','alt','win']" :key="m" :value="m" :label="m" /></el-select>
            <el-input-number v-if="action.type === 'wait'" v-model="action.milliseconds" :disabled="busy" :min="0" :max="60000" aria-label="等待毫秒" />
            <template v-if="action.type === 'condition'"><el-input v-model="action.equals" :disabled="busy" placeholder="字段等于" /><el-button :disabled="busy" @click="editCondition(action)">设置条件内动作</el-button></template>
            <el-input-number v-model="action.delay_after_ms" :disabled="busy" :min="0" :max="60000" aria-label="动作后延迟毫秒" />
            <el-button :disabled="busy || index === 0" @click="moveAction(index, -1)">上移</el-button><el-button :disabled="busy || index === profile.actions.length - 1" @click="moveAction(index, 1)">下移</el-button><el-button link type="danger" :disabled="busy" @click="profile.actions.splice(index, 1)">删除</el-button>
          </div>
        </section>
      </el-tab-pane>
      <el-tab-pane label="识别历史" name="history"><section class="surface"><div class="section-title"><h2>识别历史</h2><el-button @click="loadHistory">刷新</el-button></div>
        <el-table :data="history"><el-table-column label="时间" width="180"><template #default="{ row }">{{ new Date(row.created * 1000).toLocaleString() }}</template></el-table-column><el-table-column prop="profile" label="配置" /><el-table-column prop="state" label="状态" /><el-table-column label="字段值"><template #default="{ row }"><div v-for="(item, key) in row.fields" :key="key">{{ fieldLabelMap[key] || key }}：{{ item.value }}</div></template></el-table-column><el-table-column prop="error" label="错误" /><el-table-column label="耗时（毫秒）"><template #default="{ row }">{{ row.timings.total_ms || row.timings.entry_ms || '—' }}</template></el-table-column></el-table>
        <div class="history-pages"><el-button :disabled="historyOffset === 0" @click="historyOffset = Math.max(0, historyOffset - 50); loadHistory()">上一页</el-button><el-button :disabled="history.length < 50" @click="historyOffset += 50; loadHistory()">下一页</el-button></div>
      </section></el-tab-pane>
    </el-tabs>
    <CoordinatePicker v-if="coordinateTarget" :width="draft.hid.screen_width" :height="draft.hid.screen_height"
      :initial-x="coordinateTarget.x ?? 0" :initial-y="coordinateTarget.y ?? 0" :disabled="busy"
      @cancel="coordinateTarget = null" @confirm="applyCoordinates" />
    <el-dialog v-model="conditionDialog" title="条件内动作" width="min(600px, 92vw)"><p>可填写点击、字段填写、按键或等待动作。字段填写可设 <code>"convert_to_pinyin": true</code>，以及 <code>"pinyin_spacing": "joined"</code>（连写）或 <code>"syllables"</code>（加空格）。</p><el-input v-model="conditionJson" type="textarea" :rows="10" /><template #footer><el-button @click="conditionDialog = false">取消</el-button><el-button type="primary" @click="saveCondition">保存动作</el-button></template></el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { api, errorMessage } from '@/api/client';
import CameraPreview from '@/components/CameraPreview.vue';
import CoordinatePicker from '@/components/CoordinatePicker.vue';
const draft = ref(null), status = ref({}), history = ref([]), loading = ref(false), saving = ref(false), tab = ref('live');
const previewUrl = ref(''), previewError = ref(false), historyOffset = ref(0);
const conditionDialog = ref(false), conditionJson = ref(''); let conditionTarget = null, timer = null, tick = 0;
const coordinateTarget = ref(null);
const rotations = [0,90,180,270], regionLabels = {left:'左',top:'上',right:'右',bottom:'下'};
const phaseNames = {starting:'正在启动',waiting_paper:'等待放纸',paper_moving:'纸张移动中',recognizing:'识别中',waiting_entry:'等待录入',entering:'录入中',complete:'完成',exception:'异常',disabled:'识别已关闭'};
const charTypes = {any:'不限',digits:'数字',alnum:'字母和数字',chinese:'中文'};
const derivedTypes = {copy:'复制',surname:'姓',given_name:'名',year:'出生年',month:'出生月',day:'出生日',uppercase:'大写',lowercase:'小写'};
const actionTypes = {input_field:'填写字段',click:'点击',double_click:'双击',key:'按键',hotkey:'组合键',wait:'等待',condition:'条件动作'};
const reasons = {camera_unavailable:'摄像头暂未就绪',waiting_stability:'等待纸张稳定',press_enter_to_recognize:'按 Enter 开始识别',usb_disconnected:'请连接电脑 USB',hid_disabled:'请启用带 HID 的 USB 模式',usb_busy:'USB 正在处理报告，请稍后按 Enter',field_validation_failed:'字段校验未通过，请重新放纸',configuration_changed:'配置已切换，请重新放纸识别',hid_KeyboardFeedbackError:'键盘状态反馈未通过，本次填写已停止',entry_actions_not_configured:'请先配置填写动作',paper_removed:'申请单已取走'};
const busy = computed(() => ['recognizing','waiting_entry','entering'].includes(status.value.phase));
const profile = computed(() => draft.value?.profiles.find(p => p.id === draft.value.active_profile));
const allFields = computed(() => [...(profile.value?.fields || []), ...(profile.value?.derived_fields || [])].filter(f => f.enabled !== false));
const reasonText = computed(() => reasons[status.value.reason] || status.value.reason || '');
const fieldLabelMap = computed(() => {
  const map = { ...(status.value.field_labels || {}) };
  for (const item of [...(profile.value?.fields || []), ...(profile.value?.derived_fields || [])]) {
    if (item?.field_key) map[item.field_key] = item.label || item.field_key;
  }
  return map;
});
const resultRows = computed(() => Object.entries(status.value.fields || {}).map(([key,item]) => ({name:fieldLabelMap.value[key] || key,value:item.value,score:Math.round((item.probability || 0)*100)+'%'})));
async function load(){loading.value=true;try{const [c,s]=await Promise.all([api.get('/api/recognition/config'),api.get('/api/recognition/status')]);draft.value=c.data.config;draft.value.preview_enabled=draft.value.preview_enabled!==false;status.value=s.data;draft.value.profiles.forEach(p=>p.fields.forEach(f=>{f.roi ||= [0,0,1,1];f.regex ||= '';f.max_distance ??= .25;f.min_length ??= 0;f.max_length ??= 4096;}));await loadHistory();}catch(e){ElMessage.error(errorMessage(e));}finally{loading.value=false;}}
async function save(){saving.value=true;try{const r=await api.put('/api/recognition/config',draft.value);draft.value=r.data.config;ElMessage.success('配置已保存');}catch(e){ElMessage.error(errorMessage(e));}finally{saving.value=false;}}
async function saveReportSwitch(){try{const r=await api.get('/api/recognition/config');r.data.config.report_enabled=draft.value.report_enabled;await api.put('/api/recognition/config',r.data.config);ElMessage.success('报告上传开关已更新');}catch(e){draft.value.report_enabled=!draft.value.report_enabled;ElMessage.error(errorMessage(e));}}
async function saveRecognitionSwitch(){try{const r=await api.get('/api/recognition/config');r.data.config.enabled=draft.value.enabled;await api.put('/api/recognition/config',r.data.config);ElMessage.success(draft.value.enabled?'识别录入已启用':'识别录入已关闭；已开始的填写继续完成');}catch(e){draft.value.enabled=!draft.value.enabled;ElMessage.error(errorMessage(e));}}
async function savePreviewSwitch(){try{const r=await api.get('/api/recognition/config');r.data.config.preview_enabled=draft.value.preview_enabled;await api.put('/api/recognition/config',r.data.config);ElMessage.success(draft.value.preview_enabled?'摄像头预览已开启':'摄像头预览已关闭');}catch(e){draft.value.preview_enabled=!draft.value.preview_enabled;ElMessage.error(errorMessage(e));}}
async function loadHistory(){try{history.value=(await api.get('/api/recognition/history',{params:{limit:50,offset:historyOffset.value}})).data.items;}catch(e){ElMessage.error(errorMessage(e));}}
function addProfile(){const p=JSON.parse(JSON.stringify(profile.value));p.id='profile_'+Date.now();p.name='新配置';draft.value.profiles.push(p);draft.value.active_profile=p.id;}
async function deleteProfile(){try{await ElMessageBox.confirm('删除当前配置？','删除配置',{type:'warning'});draft.value.profiles=draft.value.profiles.filter(p=>p.id!==profile.value.id);draft.value.active_profile=draft.value.profiles[0].id;}catch{}}
function addField(){profile.value.fields.push({field_key:'field_'+Date.now(),label:'新字段',label_aliases:[],enabled:true,required:false,position:'right_then_below',char_type:'any',fixed_length:0,min_ocr_score:.65,max_distance:.25,min_length:0,max_length:4096,regex:'',roi:[0,0,1,1]});}
function addDerived(){profile.value.derived_fields.push({field_key:'derived_'+Date.now(),label:'派生字段',source:profile.value.fields[0]?.field_key || '',operation:'copy',enabled:true,required:false});}
function ensureNameSplitDerived(){
  const nameField = profile.value.fields.find(f => f.field_key === 'patient_name' && f.enabled !== false) || profile.value.fields.find(f => f.enabled !== false);
  if (!nameField) return;
  const presets = [
    { field_key: 'patient_surname', label: '姓', source: nameField.field_key, operation: 'surname', enabled: true, required: false },
    { field_key: 'patient_given_name', label: '名', source: nameField.field_key, operation: 'given_name', enabled: true, required: false }
  ];
  let added = 0;
  for (const preset of presets) {
    if (!profile.value.derived_fields.some(item => item.field_key === preset.field_key || (item.source === preset.source && item.operation === preset.operation))) {
      profile.value.derived_fields.push(preset);
      added += 1;
    }
  }
  ElMessage.success(added ? '已恢复「姓」「名」两个派生字段，记得点击保存配置' : '「姓」「名」字段已存在');
}
function derivedSources(index){return [...profile.value.fields,...profile.value.derived_fields.slice(0,index)].filter(f=>f.enabled!==false);}
function normalizeAction(a){a.x ||= 0;a.y ||= 0;a.key ||= 'tab';a.modifiers ||= [];a.milliseconds ||= 0;a.field ||= profile.value.fields[0]?.field_key || '';a.equals ||= '';a.action ||= {type:'key',key:'tab'};}
function moveAction(i,d){const a=profile.value.actions;[a[i],a[i+d]]=[a[i+d],a[i]];}
function openCoordinates(action) {
  const { screen_width, screen_height } = draft.value.hid;
  if (![screen_width, screen_height].every(value => Number.isInteger(value) && value >= 1 && value <= 16384)) {
    ElMessage.warning('请先填写有效的目标屏幕宽高');
    return;
  }
  coordinateTarget.value = action;
}
function applyCoordinates(point) {
  if (!coordinateTarget.value || busy.value) return;
  Object.assign(coordinateTarget.value, point);
  coordinateTarget.value = null;
  ElMessage.success('坐标已回填，保存配置后生效');
}
function editCondition(a){normalizeAction(a);conditionTarget=a;conditionJson.value=JSON.stringify(a.action,null,2);conditionDialog.value=true;}
function saveCondition(){try{const action=JSON.parse(conditionJson.value);if(!action || typeof action!=='object' || !action.type)throw Error('动作格式无效');conditionTarget.action=action;conditionDialog.value=false;}catch(e){ElMessage.error(e.message);}}
onMounted(async()=>{await load();timer=setInterval(async()=>{try{status.value=(await api.get('/api/recognition/status')).data;if(++tick%20===0 && tab.value==='history')await loadHistory();}catch{}},500);});
onUnmounted(()=>clearInterval(timer));
</script>

<style scoped>
.business-controls,.profile-row,.section-title,.history-pages{display:flex;align-items:center;gap:18px;flex-wrap:wrap}.business-controls label{display:flex;gap:12px;align-items:center}.live-grid{display:grid;grid-template-columns:minmax(240px,1fr) minmax(260px,1fr);gap:24px}.preview-box{min-height:300px;background:#edf1f4;display:grid;place-items:center;overflow:hidden}.preview-box img{width:100%;max-height:620px;object-fit:contain}.settings-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:18px}.section-title{justify-content:space-between}.field-table{width:100%;overflow:auto}.field-details{padding:20px}.coordinates{display:flex;gap:8px;flex-wrap:wrap}.action-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;border-bottom:1px solid #e4e7ed;padding:16px 0}.action-row>.el-select,.action-row>.el-input{width:150px}.action-row>.el-input-number{width:130px}.history-pages{justify-content:flex-end;margin-top:18px}.profile-row{margin-bottom:20px}@media(max-width:850px){.live-grid{grid-template-columns:1fr}}
.action-row > .pinyin-spacing { width: 220px; }
</style>
