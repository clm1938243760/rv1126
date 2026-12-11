<template>
  <div class="page-shell" v-loading="loading">
    <div class="page-heading">
      <h1>配置管理</h1>
      <div class="page-actions">
        <el-button :icon="Refresh" @click="loadAll">刷新</el-button>
        <el-button :icon="Upload" :loading="testing" @click="testUpload">测试上传</el-button>
        <el-button type="primary" :icon="DocumentChecked" :loading="saving" @click="saveConfig">
          保存配置并生成 XML
        </el-button>
      </div>
    </div>

    <div class="status-grid">
      <div class="status-card">
        <span class="status-label">工作模式</span>
        <strong class="status-value">{{ modeName }}</strong>
      </div>
      <div class="status-card">
        <span class="status-label">USB 连接状态</span>
        <strong class="status-value" :class="udcClass">{{ udcName }}</strong>
      </div>
      <div class="status-card">
        <span class="status-label">XML 状态</span>
        <strong class="status-value" :class="status.xml_valid ? 'success' : 'warning'">
          {{ status.xml_valid ? "有效" : "无效" }}
        </strong>
      </div>
      <div class="status-card">
        <span class="status-label">待处理报告</span>
        <strong class="status-value">{{ pendingReports }}</strong>
      </div>
      <div class="status-card">
        <span class="status-label">剩余空间</span>
        <strong class="status-value">{{ formatBytes(status.disk_free) }}</strong>
      </div>
    </div>

    <section class="surface mode-row">
      <div class="mode-copy">
        <div class="title-with-tip">
          <h2>USB 工作模式</h2>
          <HelpTip :content="modeDescription" />
        </div>
      </div>
      <el-button-group class="mode-switch">
        <el-button
          :type="form.mode === 'msc_hid' ? 'primary' : 'default'"
          :loading="switching && requestedMode === 'msc_hid'"
          @click="changeMode('msc_hid')"
        >
          U盘 + HID
        </el-button>
        <el-button
          :type="form.mode === 'printer_hid' ? 'primary' : 'default'"
          :loading="switching && requestedMode === 'printer_hid'"
          @click="changeMode('printer_hid')"
        >
          打印 + HID
        </el-button>
        <el-button
          :type="form.mode === 'msc' ? 'primary' : 'default'"
          :loading="switching && requestedMode === 'msc'"
          @click="changeMode('msc')"
        >
          仅U盘
        </el-button>
        <el-button
          :type="form.mode === 'printer' ? 'primary' : 'default'"
          :loading="switching && requestedMode === 'printer'"
          @click="changeMode('printer')"
        >
          仅打印
        </el-button>
      </el-button-group>
    </section>

    <el-form ref="formRef" :model="form" label-position="top">
      <section class="surface">
        <div class="surface-heading">
          <h2>ReportInfo.xml</h2>
          <el-tag :type="status.xml_valid ? 'success' : 'danger'" effect="light">
            {{ status.xml_valid ? "XML 有效" : "XML 无效" }}
          </el-tag>
        </div>
        <div class="form-grid">
          <el-form-item
            label="设备编码"
            prop="device_code"
            :rules="[{ required: true, message: '请输入设备编码', trigger: 'blur' }]"
          >
            <el-input v-model="form.device_code" maxlength="128" />
          </el-form-item>
          <el-form-item
            label="检查医生"
            prop="exam_doct"
            :rules="[{ required: true, message: '请输入检查医生', trigger: 'blur' }]"
          >
            <el-input v-model="form.exam_doct" maxlength="128" />
          </el-form-item>
          <el-form-item
            label="检查医生编码"
            prop="exam_doct_code"
            :rules="[{ required: true, message: '请输入检查医生编码', trigger: 'blur' }]"
          >
            <el-input v-model="form.exam_doct_code" maxlength="128" />
          </el-form-item>
          <el-form-item label="多检查次数选单（IsDoctorSelect）">
            <el-switch
              v-model="form.is_doctor_select"
              inline-prompt
              active-text="是"
              inactive-text="否"
            />
          </el-form-item>
        </div>
        <p v-if="status.xml_error" class="section-note">{{ status.xml_error }}</p>
      </section>

      <section class="surface">
        <div class="surface-heading">
          <div class="title-with-tip">
            <h2>上传配置</h2>
            <HelpTip content="U 盘报告只处理新增或内容变更的文件，不会补传盘内未变动的旧文件；开启去重后，文件名和内容均相同才算重复。" />
          </div>
        </div>
        <div class="form-grid five-columns">
          <el-form-item label="上传状态">
            <el-select v-model="form.upload_enabled">
              <el-option label="启用" :value="true" />
              <el-option label="停用" :value="false" />
            </el-select>
          </el-form-item>
          <el-form-item label="重复文件去重">
            <el-switch
              v-model="form.deduplicate"
              inline-prompt
              active-text="开"
              inactive-text="关"
            />
          </el-form-item>
          <el-form-item
            label="上传服务（IP:端口）"
            prop="endpoint_host"
            :rules="[{ validator: validateEndpoint, trigger: 'blur' }]"
          >
            <el-input v-model="form.endpoint_host" placeholder="192.0.2.139:9061" />
          </el-form-item>
          <el-form-item
            label="医院代码（hospitalCode）"
            prop="hospital_code"
            :rules="[{ required: true, message: '请输入医院代码', trigger: 'blur' }]"
          >
            <el-input v-model.trim="form.hospital_code" maxlength="128" placeholder="例如：tejian01" />
          </el-form-item>
          <el-form-item label="园区/院区编码（hospitalAreaCode）" prop="hospital_area_code">
            <el-input v-model.trim="form.hospital_area_code" maxlength="128" placeholder="例如：yuanqu002" />
          </el-form-item>
          <el-form-item label="超时（秒）">
            <el-input-number v-model="form.timeout_seconds" :min="1" :max="300" controls-position="right" />
          </el-form-item>
          <el-form-item label="重试间隔（秒）">
            <el-input-number
              v-model="form.retry_interval_seconds"
              :min="1"
              :max="86400"
              controls-position="right"
            />
          </el-form-item>
          <el-form-item label="最大尝试次数">
            <el-input-number v-model="form.max_attempts" :min="1" :max="20" controls-position="right" />
          </el-form-item>
        </div>
        <p class="section-note">
          实际上传地址：{{ endpointPreview || "请填写有效的 IP:端口" }}
        </p>
      </section>
    </el-form>

    <el-form ref="regFormRef" :model="regForm" label-position="top">
      <section class="surface">
        <div class="surface-heading">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
            <h2>终端与设备绑定注册</h2>
            <el-tag :type="regForm.terminal_code ? 'success' : 'info'" effect="light">
              {{
                regForm.terminal_code
                  ? `已绑定 · ${regForm.terminal_code}${regForm.last_hospital_code ? ` (${regForm.last_hospital_code})` : ""}`
                  : "未绑定"
              }}
            </el-tag>
          </div>
          <div class="page-actions">
            <el-button @click="fillBoardDefaults">填入本机信息</el-button>
            <el-button type="primary" :loading="registering" @click="submitRegistration">
              提交绑定注册
            </el-button>
          </div>
        </div>

        <div class="form-grid">
          <el-form-item
            label="注册接口地址（saveTerminalConfig）"
            prop="endpoint"
            :rules="[{ required: true, message: '请输入注册接口 URL', trigger: 'blur' }]"
          >
            <el-input
              v-model.trim="regForm.endpoint"
              placeholder="http://192.168.112.139:9081/api/client/saveTerminalConfig"
            />
          </el-form-item>
          <el-form-item
            label="终端名称（name / Header macCode）"
            prop="name"
            :rules="[{ required: true, message: '请输入终端名称', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.name" maxlength="128" placeholder="DESKTOP-FL4O4DI" />
          </el-form-item>
          <el-form-item label="客户端版本（clientVersion）">
            <el-input v-model.trim="regForm.client_version" maxlength="128" placeholder="1.3.1" />
          </el-form-item>

          <el-form-item
            label="医院编码（Header hospitalCode）"
            prop="hospital_code"
            :rules="[{ required: true, message: '请输入医院编码', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.hospital_code" maxlength="128" placeholder="例如：tejian01" />
          </el-form-item>
          <el-form-item
            label="院区编码（hospitalAreaCode）"
            prop="hospital_area_code"
            :rules="[{ required: true, message: '请输入院区编码', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.hospital_area_code" maxlength="128" placeholder="yuanqu002" />
          </el-form-item>
          <el-form-item
            label="科室编码（deptCode）"
            prop="dept_code"
            :rules="[{ required: true, message: '请输入科室编码', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.dept_code" maxlength="128" placeholder="TJ001" />
          </el-form-item>
          <el-form-item
            label="授权码（licenseNo）"
            prop="license_no"
            :rules="[{ required: true, message: '请输入授权码', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.license_no" maxlength="128" placeholder="32位授权码" />
          </el-form-item>

          <el-form-item label="终端 IP（ip）">
            <el-input v-model.trim="regForm.ip" maxlength="64" placeholder="自动识别本机 IP" />
          </el-form-item>
          <el-form-item
            label="网卡 MAC（macId）"
            prop="mac_id"
            :rules="[{ required: true, message: '请输入网卡 MAC 地址', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.mac_id" maxlength="64" placeholder="00:50:56:90:BF:20" />
          </el-form-item>
          <el-form-item label="采集模式（collectMode）">
            <el-input-number v-model="regForm.collect_mode" :min="0" :max="99" controls-position="right" />
          </el-form-item>

          <el-form-item label="设备编码（服务端自动返回）">
            <el-input
              v-model="regForm.device_code"
              readonly
              placeholder="无需填写，注册成功后由服务端自动返回并同步"
            />
          </el-form-item>
          <el-form-item
            label="设备名称（deviceName）"
            prop="device_name"
            :rules="[{ required: true, message: '请输入设备名称', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.device_name" maxlength="128" placeholder="例如：心电图机 / 血流动力学仪" />
          </el-form-item>
          <el-form-item
            label="检查项目编码（examItemCode）"
            prop="exam_item_code"
            :rules="[{ required: true, message: '请输入检查项目编码', trigger: 'blur' }]"
          >
            <el-input v-model.trim="regForm.exam_item_code" maxlength="128" placeholder="zysc" />
          </el-form-item>

          <el-form-item label="设备厂商（deviceCompany）">
            <el-input v-model.trim="regForm.device_company" maxlength="128" placeholder="选填，默认 -" />
          </el-form-item>
          <el-form-item label="设备型号（model）">
            <el-input v-model.trim="regForm.model" maxlength="128" placeholder="选填，默认 -" />
          </el-form-item>
          <el-form-item label="资产编号（assetCode）">
            <el-input v-model.trim="regForm.asset_code" maxlength="128" placeholder="选填" />
          </el-form-item>
        </div>

        <div class="form-grid" style="margin-top: 4px;">
          <el-form-item label="备注（remark）">
            <el-input v-model.trim="regForm.remark" maxlength="500" placeholder="选填" />
          </el-form-item>
          <el-form-item label="注册成功后同步本机配置">
            <template #label>
              <span class="title-with-tip">
                <span>注册成功后同步本机配置</span>
                <HelpTip content="开启同步后，注册成功会自动把设备编码、院区/科室编码及服务端返回的医院编码写入本机配置，并在医生信息完整时自动刷新 ReportInfo.xml。" />
              </span>
            </template>
            <el-switch
              v-model="regForm.sync_local_config"
              inline-prompt
              active-text="同步"
              inactive-text="仅注册"
            />
          </el-form-item>
        </div>

        <el-alert
          v-if="regResult.checked"
          :type="regResult.ok ? 'success' : 'error'"
          :closable="false"
          show-icon
          style="margin-top: 12px;"
          :title="regResult.ok ? `绑定注册成功（${regResult.msg || '成功'}）` : `绑定注册失败：${regResult.error}`"
        >
          <template #default>
            <div v-if="regResult.terminal" style="margin-top: 6px; font-size: 13px; line-height: 1.7;">
              <div>
                终端编码：<strong>{{ regResult.terminal.code || "-" }}</strong>
                &nbsp;|&nbsp; 终端 ID：{{ regResult.terminal.id || "-" }}
                &nbsp;|&nbsp; 医院编码：<strong>{{ regResult.terminal.hospitalCode || "-" }}</strong>
                &nbsp;|&nbsp; 科室：{{ regResult.terminal.deptName || regResult.terminal.deptCode || "-" }}
              </div>
              <div v-if="regResult.synced_fields?.length">
                已同步本机字段：{{ regResult.synced_fields.join("、") }}
                <span v-if="regResult.xml_updated">（ReportInfo.xml 已自动更新）</span>
              </div>
            </div>
            <el-table
              v-if="regResult.devices?.length"
              :data="regResult.devices"
              size="small"
              border
              style="margin-top: 10px;"
            >
              <el-table-column prop="deviceCode" label="设备编码" min-width="150" />
              <el-table-column prop="deviceName" label="设备名称" min-width="160" />
              <el-table-column prop="examItemCode" label="项目编码" min-width="100" />
              <el-table-column prop="examItemName" label="项目名称" min-width="140" />
              <el-table-column prop="bindStatus" label="绑定状态" width="90" />
            </el-table>
            <details v-if="regResult.raw_response" style="margin-top: 8px;">
              <summary style="cursor: pointer; font-size: 12px;">查看服务端原始返回</summary>
              <pre style="white-space: pre-wrap; word-break: break-all; font-size: 12px; margin: 6px 0 0;">{{ regResult.raw_response }}</pre>
            </details>
          </template>
        </el-alert>
      </section>
    </el-form>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from "vue";
import { DocumentChecked, Refresh, Upload } from "@element-plus/icons-vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { api, errorMessage } from "@/api/client";
import HelpTip from "@/components/HelpTip.vue";
import { buildUploadEndpoint, endpointToHost } from "@/utils/endpoint";
import { formatBytes } from "@/utils/format";

const formRef = ref();
const regFormRef = ref();
const loading = ref(false);
const saving = ref(false);
const testing = ref(false);
const switching = ref(false);
const registering = ref(false);
const requestedMode = ref("");
const boardDefaults = reactive({
  name: "",
  ip: "",
  mac_id: "",
  client_version: "1.3.1"
});
const regForm = reactive({
  endpoint: "http://192.168.112.139:9081/api/client/saveTerminalConfig",
  name: "",
  client_version: "1.3.1",
  hospital_code: "",
  hospital_area_code: "",
  dept_code: "",
  ip: "",
  license_no: "",
  mac_id: "",
  device_code: "",
  device_name: "",
  device_company: "",
  model: "",
  asset_code: "",
  exam_item_code: "",
  collect_mode: 1,
  remark: "",
  terminal_code: "",
  terminal_device_id: "",
  last_hospital_code: "",
  last_registered_at: "",
  sync_local_config: true
});
const regResult = reactive({
  checked: false,
  ok: false,
  msg: "",
  error: "",
  terminal: null,
  devices: [],
  synced_fields: [],
  xml_updated: false,
  raw_response: ""
});
const status = reactive({
  mode: "msc",
  udc_state: "missing",
  xml_valid: false,
  xml_error: "",
  report_counts: {},
  disk_free: 0,
  disk_total: 0
});
const form = reactive({
  mode: "msc",
  device_code: "",
  exam_doct: "",
  exam_doct_code: "",
  is_doctor_select: false,
  upload_enabled: true,
  deduplicate: true,
  endpoint_host: "",
  hospital_code: "",
  hospital_area_code: "",
  timeout_seconds: 30,
  retry_interval_seconds: 60,
  max_attempts: 3,
  cleanup_enabled: true,
  cleanup_interval_hours: 24,
  report_retention_days: 30,
  log_retention_days: 14
});

const modeOptions = {
  msc_hid: {
    label: "U盘上传 + HID",
    description: "从模拟 U 盘提取报告，同时提供 HID 键盘和鼠标。"
  },
  printer_hid: {
    label: "打印上传 + HID",
    description: "接收 USB 打印任务，同时提供 HID 键盘和鼠标。"
  },
  msc: {
    label: "仅U盘上传",
    description: "从模拟 U 盘提取报告，转换后自动上传。"
  },
  printer: {
    label: "仅打印上传",
    description: "接收 USB 打印任务，转换为 PDF 后自动上传。"
  }
};
const modeName = computed(() => modeOptions[form.mode]?.label || form.mode);
const modeDescription = computed(() => modeOptions[form.mode]?.description || "");
const endpointPreview = computed(() => {
  try {
    return buildUploadEndpoint(form.endpoint_host);
  } catch {
    return "";
  }
});
const pendingReports = computed(() => {
  const counts = status.report_counts || {};
  return Number(counts.pending || 0) + Number(counts.uploading || 0) + Number(counts.retry_wait || 0);
});
const udcName = computed(() => {
  const mapping = {
    configured: "已连接",
    "not attached": "未连接",
    attached: "连接中",
    powered: "连接中",
    default: "连接中",
    addressed: "连接中",
    suspended: "已挂起",
    missing: "控制器不可用"
  };
  return mapping[status.udc_state] || "连接中";
});
const udcClass = computed(() =>
  status.udc_state === "configured"
    ? "success"
    : ["missing", "not attached"].includes(status.udc_state)
      ? "warning"
      : ""
);

function validateEndpoint(rule, value, callback) {
  try {
    buildUploadEndpoint(value);
    callback();
  } catch (error) {
    callback(error);
  }
}

async function loadAll() {
  loading.value = true;
  try {
    const [statusResponse, configResponse, regResponse] = await Promise.all([
      api.get("/api/status"),
      api.get("/api/config"),
      api.get("/api/terminal/register").catch(() => null)
    ]);
    Object.assign(status, statusResponse.data);
    const config = configResponse.data;
    Object.assign(form, config, {
      endpoint_host: endpointToHost(config.endpoint),
      mode: config.mode
    });
    if (regResponse?.data?.config) {
      Object.assign(regForm, regResponse.data.config);
    }
    if (regResponse?.data?.board_defaults) {
      Object.assign(boardDefaults, regResponse.data.board_defaults);
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, "加载配置失败"));
  } finally {
    loading.value = false;
  }
}

function fillBoardDefaults() {
  if (boardDefaults.name) regForm.name = boardDefaults.name;
  if (boardDefaults.ip) regForm.ip = boardDefaults.ip;
  if (boardDefaults.mac_id) regForm.mac_id = boardDefaults.mac_id;
  if (boardDefaults.client_version) regForm.client_version = boardDefaults.client_version;
  if (!regForm.hospital_code && form.hospital_code) regForm.hospital_code = form.hospital_code;
  if (!regForm.hospital_area_code && form.hospital_area_code) regForm.hospital_area_code = form.hospital_area_code;
  ElMessage.success("已填入本机主机名、IP 与网卡 MAC");
}

async function submitRegistration() {
  const valid = await regFormRef.value?.validate().catch(() => false);
  if (!valid || registering.value) return;
  registering.value = true;
  try {
    const { data } = await api.post("/api/terminal/register", {
      endpoint: regForm.endpoint,
      name: regForm.name,
      client_version: regForm.client_version,
      hospital_code: regForm.hospital_code,
      hospital_area_code: regForm.hospital_area_code,
      dept_code: regForm.dept_code,
      ip: regForm.ip,
      license_no: regForm.license_no,
      mac_id: regForm.mac_id,
      device_code: "",
      device_name: regForm.device_name,
      device_company: regForm.device_company,
      model: regForm.model,
      asset_code: regForm.asset_code,
      exam_item_code: regForm.exam_item_code,
      collect_mode: regForm.collect_mode,
      remark: regForm.remark,
      sync_local_config: regForm.sync_local_config
    });
    Object.assign(regResult, {
      checked: true,
      ok: true,
      msg: data.msg || "成功",
      error: "",
      terminal: data.terminal || null,
      devices: Array.isArray(data.devices) ? data.devices : [],
      synced_fields: Array.isArray(data.synced_fields) ? data.synced_fields : [],
      xml_updated: Boolean(data.xml_updated),
      raw_response: data.raw_response || ""
    });
    if (data.config) {
      Object.assign(regForm, data.config);
    }
    const codeHint = data.returned_device_code ? `（设备编码：${data.returned_device_code}）` : "";
    ElMessage.success(
      data.xml_updated
        ? `终端与设备绑定成功${codeHint}，已回填并刷新 ReportInfo.xml`
        : `终端与设备绑定注册成功${codeHint}`
    );
    await loadAll();
  } catch (error) {
    const resp = error?.response?.data || {};
    const msg = resp.error || errorMessage(error, "绑定注册失败");
    Object.assign(regResult, {
      checked: true,
      ok: false,
      msg: "",
      error: msg,
      terminal: resp.terminal || null,
      devices: Array.isArray(resp.devices) ? resp.devices : [],
      synced_fields: [],
      xml_updated: false,
      raw_response: resp.raw_response || ""
    });
    ElMessage.error(msg);
  } finally {
    registering.value = false;
  }
}

async function saveConfig() {
  const valid = await formRef.value?.validate().catch(() => false);
  if (!valid || saving.value) return;
  saving.value = true;
  try {
    const endpoint = buildUploadEndpoint(form.endpoint_host);
    const { data } = await api.put("/api/config", {
      device_code: form.device_code,
      exam_doct: form.exam_doct,
      exam_doct_code: form.exam_doct_code,
      is_doctor_select: form.is_doctor_select,
      upload_enabled: form.upload_enabled,
      deduplicate: form.deduplicate,
      endpoint,
      hospital_code: form.hospital_code,
      hospital_area_code: form.hospital_area_code,
      timeout_seconds: form.timeout_seconds,
      retry_interval_seconds: form.retry_interval_seconds,
      max_attempts: form.max_attempts,
      cleanup_enabled: form.cleanup_enabled,
      cleanup_interval_hours: form.cleanup_interval_hours,
      report_retention_days: form.report_retention_days,
      log_retention_days: form.log_retention_days
    });
    if (data.warning) {
      ElMessage.warning("配置已保存，但采集服务重启失败，请检查服务状态");
    } else {
      ElMessage.success("配置已保存，ReportInfo.xml 已重新生成");
    }
    await loadAll();
  } catch (error) {
    ElMessage.error(errorMessage(error, "保存配置失败"));
  } finally {
    saving.value = false;
  }
}

async function changeMode(mode) {
  if (mode === form.mode || switching.value) return;
  const label = modeOptions[mode]?.label || mode;
  try {
    await ElMessageBox.confirm(
      `切换到“${label}”会短暂重建 USB 复合设备，是否继续？`,
      "切换工作模式",
      { type: "warning", confirmButtonText: "确认切换", cancelButtonText: "取消" }
    );
  } catch {
    return;
  }
  switching.value = true;
  requestedMode.value = mode;
  try {
    await api.post("/api/gadget/switch", { mode });
    form.mode = mode;
    status.mode = mode;
    ElMessage.success(`已切换为${label}`);
    await loadAll();
  } catch (error) {
    ElMessage.error(errorMessage(error, "模式切换失败"));
  } finally {
    switching.value = false;
    requestedMode.value = "";
  }
}

async function testUpload() {
  testing.value = true;
  try {
    const { data } = await api.post("/api/upload/test");
    if (data.ok) {
      ElMessage.success(`测试完成，已处理 ${data.processed} 份报告`);
    } else {
      ElMessage.warning("当前没有可测试上传的待处理报告");
    }
    await loadAll();
  } catch (error) {
    ElMessage.error(errorMessage(error, "测试上传失败"));
  } finally {
    testing.value = false;
  }
}

onMounted(loadAll);
</script>
