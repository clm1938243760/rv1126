<template>
  <el-dialog
    :model-value="true"
    title="设备屏幕采集工作台"
    width="min(1220px, 96vw)"
    top="4vh"
    append-to-body
    :close-on-click-modal="false"
    class="screen-workbench-dialog"
    @update:model-value="onDialogToggle"
  >
    <div class="wb-topbar">
      <div class="wb-topbar-left">
        <el-radio-group v-model="workMode" size="small">
          <el-radio-button value="anchors">1. 框选校验锚点</el-radio-button>
          <el-radio-button value="coords">2. 画面一键定位坐标</el-radio-button>
        </el-radio-group>
        <el-radio-group v-model="imageSource" size="small" @change="onSourceChange">
          <el-radio-button value="template" :disabled="!hasTemplate">基准画面</el-radio-button>
          <el-radio-button value="live">实时画面</el-radio-button>
        </el-radio-group>
      </div>
      <div class="wb-topbar-right">
        <el-select
          v-model="screenGuard.device"
          size="small"
          style="width: 210px"
          :disabled="disabled"
          placeholder="选择采集卡"
        >
          <el-option label="自动检测采集卡 (auto)" value="auto" />
          <el-option
            v-for="dev in devices"
            :key="dev.path"
            :label="`${dev.name} (${dev.path})`"
            :value="dev.path"
          />
        </el-select>
        <el-button size="small" :icon="Refresh" :loading="devicesLoading" @click="loadDevices">设备</el-button>
        <el-button size="small" :loading="frameLoading" @click="refreshLiveFrame">刷新实时画面</el-button>
        <el-button
          size="small"
          type="primary"
          plain
          :disabled="disabled"
          :loading="capturing"
          @click="captureTemplate"
        >
          设为基准画面
        </el-button>
        <el-button
          size="small"
          type="success"
          :loading="testing"
          :disabled="!hasTemplate || !screenGuard.anchors.length"
          @click="runMatchTest"
        >
          测试匹配
        </el-button>
      </div>
    </div>

    <div class="wb-body">
      <div class="wb-canvas-col">
        <div class="wb-stage-wrap">
          <div
            v-if="currentImgUrl"
            ref="stageRef"
            class="wb-stage"
            :class="{
              'mode-anchors': workMode === 'anchors',
              'mode-coords': workMode === 'coords'
            }"
            @pointerdown="onStagePointerDown"
            @pointermove="onStagePointerMove"
            @pointerup="onStagePointerUp"
            @pointercancel="onStagePointerCancel"
          >
            <img
              :src="currentImgUrl"
              class="wb-stage-img"
              draggable="false"
              @load="onImageLoad"
              @error="onImageError"
            />

            <template v-if="workMode === 'anchors'">
              <div
                v-for="(anchor, idx) in screenGuard.anchors"
                :key="anchor.id"
                class="wb-anchor-box"
                :class="{
                  'is-locator': screenGuard.mode === 'window' && anchor.role === 'locator',
                  'is-selected': selectedAnchorId === anchor.id
                }"
                :style="rectStyle(anchor)"
                @pointerdown.stop="selectedAnchorId = anchor.id"
              >
                <span class="wb-anchor-tag">
                  {{ screenGuard.mode === "window" && anchor.role === "locator" ? "主定位" : `#${idx + 1}` }}
                  · {{ anchor.label }}
                </span>
              </div>

              <div
                v-if="drawRect"
                class="wb-anchor-box is-drawing"
                :style="rectStyle(drawRect)"
              />

              <template v-if="imageSource === 'live' && testResult?.anchors?.length">
                <div
                  v-for="m in testResult.anchors"
                  :key="`match-${m.id}`"
                  class="wb-match-box"
                  :class="m.passed ? 'is-ok' : 'is-fail'"
                  :style="matchRectStyle(m)"
                >
                  <span class="wb-match-badge">
                    {{ m.label }} {{ (m.score * 100).toFixed(0) }}%
                  </span>
                </div>
              </template>
            </template>

            <template v-if="workMode === 'coords'">
              <div
                v-if="screenGuard.mode === 'window' && locatorAnchor"
                class="wb-locator-ref"
                :style="rectStyle(locatorAnchor)"
              >
                <span class="wb-locator-ref-tag">窗口主锚点基准</span>
              </div>

              <div
                v-for="step in coordSteps"
                :key="step.id"
                class="wb-pin"
                :class="{
                  'is-active': selectedStepId === step.id,
                  'is-unset': !step.ref.x && !step.ref.y
                }"
                :style="pinStyle(step.ref)"
                :title="`${step.badge} ${step.title} (${step.ref.x}, ${step.ref.y})`"
                @pointerdown.stop="onPinPointerDown($event, step)"
              >
                <span class="wb-pin-dot">{{ step.badge }}</span>
                <span class="wb-pin-label">{{ step.shortTitle }}</span>
              </div>
            </template>

            <div v-if="testResult && imageSource === 'live'" class="wb-hud-pill" :class="testResult.matched ? 'is-ok' : 'is-fail'">
              <strong>{{ testResult.matched ? "画面匹配通过" : "画面未匹配" }}</strong>
              <span v-if="testResult.offset && (testResult.offset.dx || testResult.offset.dy)">
                偏移 ΔX={{ formatSigned(testResult.offset.dx) }}, ΔY={{ formatSigned(testResult.offset.dy) }}
              </span>
              <span>{{ testResult.elapsed_ms }} ms</span>
              <span v-if="nativeAccel">C 加速</span>
            </div>
          </div>

          <div v-else class="wb-empty-stage">
            <p>{{ imgError || "尚未加载设备画面" }}</p>
            <div class="wb-empty-actions">
              <el-button type="primary" :loading="frameLoading" @click="refreshLiveFrame">获取实时画面</el-button>
              <el-button plain :disabled="disabled" :loading="capturing" @click="captureTemplate">截取基准画面</el-button>
            </div>
          </div>
        </div>

        <div class="wb-canvas-footer">
          <span>画面分辨率：{{ imgWidth }} × {{ imgHeight }}</span>
          <span>目标 HID 屏幕：{{ hid.screen_width }} × {{ hid.screen_height }}</span>
          <span v-if="hoverPos">指针位置：X {{ hoverPos.x }}, Y {{ hoverPos.y }}</span>
          <span v-if="workMode === 'anchors'" class="wb-footer-tip">在画面上按住左键拖拽框选静态标志区域（最多 8 个）</span>
          <span v-else class="wb-footer-tip">点击画面设置当前选中步骤的坐标，也可直接拖动圆点微调</span>
        </div>
      </div>

      <div class="wb-side-col">
        <template v-if="workMode === 'anchors'">
          <div class="wb-side-section">
            <div class="wb-side-head">
              <div class="title-with-tip">
                <strong>匹配模式</strong>
                <HelpTip content="全屏固定：软件全屏不动，校验多个固定锚点。可拖动窗口：先全屏定位蓝色「主定位锚点」，再按相对偏移校验其他锚点，录入时自动平移全部坐标。" />
              </div>
              <el-tag v-if="nativeAccel !== null" size="small" :type="nativeAccel ? 'success' : 'info'" effect="plain">
                {{ nativeAccel ? "ARM64 C 加速" : "Python 匹配" }}
              </el-tag>
            </div>
            <el-radio-group v-model="screenGuard.mode" size="small" :disabled="disabled" style="width: 100%" @change="onGuardModeChange">
              <el-radio-button value="fullscreen">全屏固定画面</el-radio-button>
              <el-radio-button value="window">可拖动窗口</el-radio-button>
            </el-radio-group>
            <div class="wb-param-row">
              <label>
                <span>匹配阈值</span>
                <el-input-number
                  v-model="screenGuard.match_threshold"
                  size="small"
                  :disabled="disabled"
                  :min="0.5"
                  :max="0.99"
                  :step="0.02"
                  :precision="2"
                  controls-position="right"
                />
              </label>
              <label v-if="screenGuard.mode === 'fullscreen'">
                <span>容差(px)</span>
                <el-input-number
                  v-model="screenGuard.search_margin_px"
                  size="small"
                  :disabled="disabled"
                  :min="0"
                  :max="200"
                  controls-position="right"
                />
              </label>
              <label v-else>
                <span>校验容差(px)</span>
                <el-input-number
                  v-model="screenGuard.window_verify_margin_px"
                  size="small"
                  :disabled="disabled"
                  :min="0"
                  :max="100"
                  controls-position="right"
                />
              </label>
            </div>
          </div>

          <div class="wb-side-section wb-side-list-wrap">
            <div class="wb-side-head">
              <strong>校验锚点（{{ screenGuard.anchors.length }}/8）</strong>
              <el-button
                v-if="screenGuard.anchors.length"
                link
                size="small"
                type="danger"
                :disabled="disabled"
                @click="screenGuard.anchors.splice(0)"
              >
                清空
              </el-button>
            </div>
            <div v-if="!screenGuard.anchors.length" class="wb-side-empty">
              请先点击「设为基准画面」，再在左侧画面上拖拽框选按钮、Logo、标题栏等不变区域。
            </div>
            <div v-else class="wb-anchor-list">
              <div
                v-for="(anchor, idx) in screenGuard.anchors"
                :key="anchor.id"
                class="wb-anchor-card"
                :class="{
                  'is-selected': selectedAnchorId === anchor.id,
                  'is-locator': screenGuard.mode === 'window' && anchor.role === 'locator'
                }"
                @click="selectedAnchorId = anchor.id"
              >
                <div class="wb-anchor-card-top">
                  <el-input
                    v-model="anchor.label"
                    size="small"
                    :disabled="disabled"
                    maxlength="40"
                    placeholder="锚点名称"
                  />
                  <el-button
                    link
                    size="small"
                    type="danger"
                    :disabled="disabled"
                    @click.stop="removeAnchor(idx)"
                  >
                    删
                  </el-button>
                </div>
                <div class="wb-anchor-card-meta">
                  <span>({{ anchor.x }}, {{ anchor.y }}) · {{ anchor.w }}×{{ anchor.h }}</span>
                  <el-button
                    v-if="screenGuard.mode === 'window'"
                    size="small"
                    :type="anchor.role === 'locator' ? 'primary' : 'default'"
                    plain
                    :disabled="disabled"
                    @click.stop="setLocatorAnchor(anchor)"
                  >
                    {{ anchor.role === "locator" ? "主定位锚点" : "设为主定位" }}
                  </el-button>
                </div>
              </div>
            </div>
          </div>

          <div v-if="testResult" class="wb-side-section wb-test-box">
            <div class="wb-side-head">
              <el-tag :type="testResult.matched ? 'success' : 'danger'" size="small">
                {{ testResult.matched ? "匹配通过" : "匹配失败" }}
              </el-tag>
              <span class="wb-muted">{{ testResult.elapsed_ms }} ms</span>
            </div>
            <div v-if="!testResult.matched && testResultReason" class="wb-error-text">{{ testResultReason }}</div>
            <div v-if="testResult.offset" class="wb-muted">
              窗口偏移：ΔX={{ formatSigned(testResult.offset.dx) }}，ΔY={{ formatSigned(testResult.offset.dy) }}
            </div>
            <div v-for="m in testResult.anchors || []" :key="m.id" class="wb-score-row">
              <span>{{ m.label }}</span>
              <span :class="m.passed ? 'is-ok' : 'is-fail'">{{ (m.score * 100).toFixed(1) }}%</span>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="wb-side-section">
            <div class="wb-side-head">
              <div class="title-with-tip">
                <strong>一键定位录入坐标</strong>
                <HelpTip content="依次点击左侧画面中的输入框或按钮位置即可自动赋值并跳到下一步。窗口模式下会自动显示相对主定位锚点的偏移量，运行时随窗口拖动同步平移。" />
              </div>
            </div>
            <label class="wb-check-row">
              <el-checkbox v-model="autoAdvance">点击画面后自动跳到下一步</el-checkbox>
            </label>
            <div v-if="screenGuard.mode === 'window'" class="wb-window-rel-banner">
              <template v-if="locatorAnchor">
                相对基准：<strong>{{ locatorAnchor.label }}</strong> ({{ locatorAnchor.x }}, {{ locatorAnchor.y }})
              </template>
              <template v-else>
                窗口模式尚未框选「主定位锚点」，建议先在步骤 1 框选标题栏或窗口特征。
              </template>
            </div>
          </div>

          <div class="wb-side-section wb-side-list-wrap">
            <div class="wb-side-head">
              <strong>坐标步骤（{{ coordSteps.length }}）</strong>
            </div>
            <div v-if="!coordSteps.length" class="wb-side-empty">
              当前模式的录入流程中还没有需要坐标的步骤（填写字段 / 点击 / 双击 / 性别分支点击）。请先在录入流程中添加步骤。
            </div>
            <div v-else class="wb-step-list">
              <div
                v-for="step in coordSteps"
                :key="step.id"
                class="wb-step-card"
                :class="{ 'is-selected': selectedStepId === step.id }"
                @click="selectedStepId = step.id"
              >
                <div class="wb-step-head">
                  <span class="wb-step-badge">{{ step.badge }}</span>
                  <strong class="wb-step-title">{{ step.title }}</strong>
                </div>
                <div class="wb-step-coords">
                  <span>X {{ step.ref.x ?? 0 }}, Y {{ step.ref.y ?? 0 }}</span>
                  <span v-if="screenGuard.mode === 'window' && locatorAnchor" class="wb-rel-offset">
                    相对 {{ formatSigned((step.ref.x ?? 0) - locatorHidOrigin.x) }}, {{ formatSigned((step.ref.y ?? 0) - locatorHidOrigin.y) }}
                  </span>
                </div>
              </div>
            </div>
          </div>

          <div v-if="activeStep" class="wb-side-section wb-finetune-box">
            <div class="wb-side-head">
              <strong>微调：{{ activeStep.title }}</strong>
              <el-button size="small" plain :disabled="disabled" :loading="mousePreviewing" @click="verifyPointOnTarget">
                移鼠标验证
              </el-button>
            </div>
            <div class="wb-param-row">
              <label>
                <span>X</span>
                <el-input-number
                  v-model="activeStep.ref.x"
                  size="small"
                  :disabled="disabled"
                  :min="0"
                  :max="Math.max(0, hid.screen_width - 1)"
                  controls-position="right"
                />
              </label>
              <label>
                <span>Y</span>
                <el-input-number
                  v-model="activeStep.ref.y"
                  size="small"
                  :disabled="disabled"
                  :min="0"
                  :max="Math.max(0, hid.screen_height - 1)"
                  controls-position="right"
                />
              </label>
            </div>
          </div>
        </template>
      </div>
    </div>

    <template #footer>
      <div class="wb-footer-bar">
        <span class="wb-muted">修改完成后请点击主页面右上角「保存配置」使设置生效。</span>
        <el-button type="primary" @click="emit('close')">完成</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { Refresh } from "@element-plus/icons-vue";
import { ElMessage } from "element-plus";
import { computed, onMounted, ref, watch } from "vue";
import { api, errorMessage } from "@/api/client";
import HelpTip from "@/components/HelpTip.vue";

const props = defineProps({
  screenGuard: { type: Object, required: true },
  actions: { type: Array, required: true },
  fieldLabelMap: { type: Object, default: () => ({}) },
  hid: { type: Object, required: true },
  initialMode: { type: String, default: "anchors" },
  disabled: Boolean
});

const emit = defineEmits(["close"]);

const workMode = ref(props.initialMode === "coords" ? "coords" : "anchors");
const hasTemplate = computed(() => Boolean(props.screenGuard.template_id));
const imageSource = ref(hasTemplate.value ? "template" : "live");
const templateVersion = ref(Date.now());
const liveVersion = ref(0);
const imgWidth = ref(props.screenGuard.template_width || 1920);
const imgHeight = ref(props.screenGuard.template_height || 1080);
const imgError = ref("");

const devices = ref([]);
const nativeAccel = ref(null);
const devicesLoading = ref(false);
const frameLoading = ref(false);
const capturing = ref(false);
const testing = ref(false);
const testResult = ref(null);
const mousePreviewing = ref(false);

const stageRef = ref(null);
const selectedAnchorId = ref("");
const drawStart = ref(null);
const drawRect = ref(null);
const hoverPos = ref(null);

const autoAdvance = ref(true);
const selectedStepId = ref("");
const draggingPin = ref(null);

const currentImgUrl = computed(() => {
  if (imageSource.value === "template" && hasTemplate.value) {
    return `/api/recognition/screen-guard/template?t=${templateVersion.value}`;
  }
  if (imageSource.value === "live" && liveVersion.value > 0) {
    const dev = encodeURIComponent(props.screenGuard.device || "auto");
    return `/api/recognition/screen-guard/frame?device=${dev}&t=${liveVersion.value}`;
  }
  return "";
});

const locatorAnchor = computed(() => {
  const list = props.screenGuard.anchors || [];
  return list.find((a) => a.role === "locator") || list[0] || null;
});

const locatorHidOrigin = computed(() => {
  const a = locatorAnchor.value;
  if (!a) return { x: 0, y: 0 };
  const tw = props.screenGuard.template_width || imgWidth.value || 1920;
  const th = props.screenGuard.template_height || imgHeight.value || 1080;
  return {
    x: Math.round((a.x * props.hid.screen_width) / Math.max(1, tw)),
    y: Math.round((a.y * props.hid.screen_height) / Math.max(1, th))
  };
});

const coordSteps = computed(() => {
  const out = [];
  const typeNames = {
    input_field: "填写",
    click: "点击",
    double_click: "双击"
  };
  (props.actions || []).forEach((action, idx) => {
    const stepNo = idx + 1;
    if (["input_field", "click", "double_click"].includes(action.type)) {
      const fieldName = action.type === "input_field" ? (props.fieldLabelMap[action.field] || action.field || "字段") : "";
      const title = action.type === "input_field" ? `填写 · ${fieldName}` : typeNames[action.type];
      out.push({
        id: `top-${idx}`,
        badge: String(stepNo),
        title,
        shortTitle: fieldName || typeNames[action.type],
        ref: action
      });
    } else if (action.type === "gender_branch") {
      (action.male_actions || []).forEach((sub, sIdx) => {
        if (["click", "double_click"].includes(sub.type)) {
          out.push({
            id: `gender-${idx}-m-${sIdx}`,
            badge: `男${sIdx + 1}`,
            title: `性别[男] · ${typeNames[sub.type]} #${sIdx + 1}`,
            shortTitle: `男${sIdx + 1}`,
            ref: sub
          });
        }
      });
      (action.female_actions || []).forEach((sub, sIdx) => {
        if (["click", "double_click"].includes(sub.type)) {
          out.push({
            id: `gender-${idx}-f-${sIdx}`,
            badge: `女${sIdx + 1}`,
            title: `性别[女] · ${typeNames[sub.type]} #${sIdx + 1}`,
            shortTitle: `女${sIdx + 1}`,
            ref: sub
          });
        }
      });
    } else if (action.type === "condition" && action.action && ["input_field", "click", "double_click"].includes(action.action.type)) {
      out.push({
        id: `cond-${idx}`,
        badge: `C${stepNo}`,
        title: `条件 · ${typeNames[action.action.type]}`,
        shortTitle: `条件${stepNo}`,
        ref: action.action
      });
    }
  });
  return out;
});

const activeStep = computed(() => coordSteps.value.find((s) => s.id === selectedStepId.value) || null);
const testResultReason = computed(() => {
  const r = testResult.value?.reason || testResult.value?.error || "";
  const map = {
    screen_mismatch: "部分或全部锚点未达到阈值（注意：纯色无纹理区域得分会为 0）",
    screen_capture_unavailable: "USB 采集卡未就绪或无信号",
    screen_template_missing: "尚未截取基准画面",
    screen_guard_not_configured: "请先框选至少 1 个校验锚点"
  };
  return map[r] || r;
});

watch(
  coordSteps,
  (steps) => {
    if (!steps.length) {
      selectedStepId.value = "";
    } else if (!steps.some((s) => s.id === selectedStepId.value)) {
      selectedStepId.value = steps[0].id;
    }
  },
  { immediate: true }
);

function formatSigned(val) {
  const n = Number(val) || 0;
  return n >= 0 ? `+${n}` : String(n);
}

function rectStyle(r) {
  const w = Math.max(1, imgWidth.value);
  const h = Math.max(1, imgHeight.value);
  return {
    left: `${(r.x / w) * 100}%`,
    top: `${(r.y / h) * 100}%`,
    width: `${(r.w / w) * 100}%`,
    height: `${(r.h / h) * 100}%`
  };
}

function matchRectStyle(m) {
  const w = Math.max(1, imgWidth.value);
  const h = Math.max(1, imgHeight.value);
  return {
    left: `${((m.matched_x ?? m.expected_x ?? 0) / w) * 100}%`,
    top: `${((m.matched_y ?? m.expected_y ?? 0) / h) * 100}%`,
    width: `${((m.w ?? 0) / w) * 100}%`,
    height: `${((m.h ?? 0) / h) * 100}%`
  };
}

function pinStyle(refObj) {
  const hw = Math.max(1, props.hid.screen_width || 1920);
  const hh = Math.max(1, props.hid.screen_height || 1080);
  const x = Math.max(0, Math.min(hw - 1, Number(refObj.x) || 0));
  const y = Math.max(0, Math.min(hh - 1, Number(refObj.y) || 0));
  return {
    left: `${(x / hw) * 100}%`,
    top: `${(y / hh) * 100}%`
  };
}

function eventToImagePoint(event) {
  const el = stageRef.value;
  if (!el) return null;
  const rect = el.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;
  const rx = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  const ry = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
  return {
    rx,
    ry,
    imgX: Math.round(rx * (imgWidth.value - 1)),
    imgY: Math.round(ry * (imgHeight.value - 1)),
    hidX: Math.round(rx * (Math.max(1, props.hid.screen_width) - 1)),
    hidY: Math.round(ry * (Math.max(1, props.hid.screen_height) - 1))
  };
}

function onImageLoad(event) {
  const img = event.target;
  if (img.naturalWidth > 0 && img.naturalHeight > 0) {
    imgWidth.value = img.naturalWidth;
    imgHeight.value = img.naturalHeight;
  }
  imgError.value = "";
  frameLoading.value = false;
}

function onImageError() {
  frameLoading.value = false;
  imgError.value = imageSource.value === "template" ? "基准画面加载失败，请重新截取" : "未能从采集卡获取到画面，请检查采集卡连接";
}

function onSourceChange(val) {
  if (val === "live" && liveVersion.value === 0) {
    refreshLiveFrame();
  }
}

async function loadDevices() {
  devicesLoading.value = true;
  try {
    const { data } = await api.get("/api/recognition/screen-guard/devices");
    devices.value = data.devices || [];
    nativeAccel.value = Boolean(data.native_accel);
  } catch (e) {
    ElMessage.error(errorMessage(e, "检测采集卡失败"));
  } finally {
    devicesLoading.value = false;
  }
}

function refreshLiveFrame() {
  frameLoading.value = true;
  imgError.value = "";
  imageSource.value = "live";
  liveVersion.value = Date.now();
}

async function captureTemplate() {
  capturing.value = true;
  try {
    const { data } = await api.post("/api/recognition/screen-guard/capture-template", {
      device: props.screenGuard.device,
      capture_width: props.screenGuard.capture_width,
      capture_height: props.screenGuard.capture_height
    });
    props.screenGuard.template_id = data.template_id;
    props.screenGuard.template_width = data.template_width;
    props.screenGuard.template_height = data.template_height;
    props.screenGuard.template_updated_at = data.template_updated_at;
    imgWidth.value = data.template_width || imgWidth.value;
    imgHeight.value = data.template_height || imgHeight.value;
    templateVersion.value = Date.now();
    imageSource.value = "template";
    testResult.value = null;
    ElMessage.success(`已截取基准画面（${data.template_width}×${data.template_height}）`);
  } catch (e) {
    ElMessage.error(errorMessage(e, "截取基准画面失败"));
  } finally {
    capturing.value = false;
  }
}

async function runMatchTest() {
  testing.value = true;
  try {
    const { data } = await api.post("/api/recognition/screen-guard/test", props.screenGuard);
    testResult.value = data;
    imageSource.value = "live";
    liveVersion.value = Date.now();
    if (data.matched) {
      ElMessage.success(`匹配通过（${data.elapsed_ms} ms）`);
    } else {
      ElMessage.warning(data.error || "当前画面与基准画面不匹配");
    }
  } catch (e) {
    ElMessage.error(errorMessage(e, "测试匹配失败"));
  } finally {
    testing.value = false;
  }
}

function onGuardModeChange(mode) {
  if (mode === "window" && props.screenGuard.anchors.length) {
    if (!props.screenGuard.anchors.some((a) => a.role === "locator")) {
      props.screenGuard.anchors[0].role = "locator";
    }
  }
}

function setLocatorAnchor(target) {
  props.screenGuard.anchors.forEach((a) => {
    a.role = a.id === target.id ? "locator" : "verify";
  });
}

function removeAnchor(idx) {
  const removed = props.screenGuard.anchors.splice(idx, 1)[0];
  if (removed && selectedAnchorId.value === removed.id) {
    selectedAnchorId.value = props.screenGuard.anchors[0]?.id || "";
  }
  if (props.screenGuard.mode === "window" && props.screenGuard.anchors.length) {
    if (!props.screenGuard.anchors.some((a) => a.role === "locator")) {
      props.screenGuard.anchors[0].role = "locator";
    }
  }
}

function onStagePointerDown(event) {
  if (event.button !== 0) return;
  const pt = eventToImagePoint(event);
  if (!pt) return;

  if (workMode.value === "anchors") {
    if (props.disabled) return;
    if (!hasTemplate.value) {
      ElMessage.warning("请先点击「设为基准画面」后再框选锚点");
      return;
    }
    if (props.screenGuard.anchors.length >= 8) {
      ElMessage.warning("最多支持 8 个校验锚点");
      return;
    }
    stageRef.value?.setPointerCapture?.(event.pointerId);
    drawStart.value = { x: pt.imgX, y: pt.imgY, pointerId: event.pointerId };
    drawRect.value = { x: pt.imgX, y: pt.imgY, w: 0, h: 0 };
    return;
  }

  if (workMode.value === "coords") {
    if (props.disabled || !activeStep.value) return;
    activeStep.value.ref.x = pt.hidX;
    activeStep.value.ref.y = pt.hidY;
    if (autoAdvance.value) {
      const idx = coordSteps.value.findIndex((s) => s.id === activeStep.value.id);
      if (idx >= 0 && idx + 1 < coordSteps.value.length) {
        selectedStepId.value = coordSteps.value[idx + 1].id;
      }
    }
  }
}

function onPinPointerDown(event, step) {
  selectedStepId.value = step.id;
  if (props.disabled || event.button !== 0) return;
  stageRef.value?.setPointerCapture?.(event.pointerId);
  draggingPin.value = { step, pointerId: event.pointerId };
}

function onStagePointerMove(event) {
  const pt = eventToImagePoint(event);
  if (!pt) return;
  hoverPos.value = workMode.value === "anchors" ? { x: pt.imgX, y: pt.imgY } : { x: pt.hidX, y: pt.hidY };

  if (drawStart.value) {
    const x0 = Math.min(drawStart.value.x, pt.imgX);
    const y0 = Math.min(drawStart.value.y, pt.imgY);
    const x1 = Math.max(drawStart.value.x, pt.imgX);
    const y1 = Math.max(drawStart.value.y, pt.imgY);
    drawRect.value = { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
    return;
  }

  if (draggingPin.value) {
    draggingPin.value.step.ref.x = pt.hidX;
    draggingPin.value.step.ref.y = pt.hidY;
  }
}

function onStagePointerUp(event) {
  if (drawStart.value && drawRect.value) {
    const r = drawRect.value;
    drawStart.value = null;
    drawRect.value = null;
    if (r.w >= 16 && r.h >= 16) {
      const hasLocator = props.screenGuard.anchors.some((a) => a.role === "locator");
      const role = props.screenGuard.mode === "window" && !hasLocator ? "locator" : "verify";
      const idx = props.screenGuard.anchors.length + 1;
      const anchor = {
        id: `anchor_${Date.now().toString(36)}_${idx}`,
        label: role === "locator" ? "主定位区域" : `锚点 ${idx}`,
        role,
        x: r.x,
        y: r.y,
        w: r.w,
        h: r.h
      };
      props.screenGuard.anchors.push(anchor);
      selectedAnchorId.value = anchor.id;
    }
  }
  if (draggingPin.value) {
    draggingPin.value = null;
  }
  try {
    stageRef.value?.releasePointerCapture?.(event.pointerId);
  } catch {
    // ignore
  }
}

function onStagePointerCancel() {
  drawStart.value = null;
  drawRect.value = null;
  draggingPin.value = null;
}

async function verifyPointOnTarget() {
  if (!activeStep.value) return;
  mousePreviewing.value = true;
  try {
    await api.post(
      "/api/recognition/mouse-preview",
      {
        x: Number(activeStep.value.ref.x) || 0,
        y: Number(activeStep.value.ref.y) || 0,
        width: props.hid.screen_width,
        height: props.hid.screen_height
      },
      { timeout: 3000 }
    );
    ElMessage.success("已移动目标电脑鼠标到该坐标");
  } catch (e) {
    ElMessage.error(errorMessage(e, "移动鼠标失败"));
  } finally {
    mousePreviewing.value = false;
  }
}

function onDialogToggle(open) {
  if (!open) emit("close");
}

onMounted(async () => {
  await loadDevices();
  if (!hasTemplate.value) {
    refreshLiveFrame();
  }
});
</script>

<style scoped>
.wb-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid #e4eaf0;
}

.wb-topbar-left,
.wb-topbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.wb-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 16px;
  margin-top: 12px;
  min-height: 500px;
}

.wb-canvas-col {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.wb-stage-wrap {
  flex: 1;
  background: #141c24;
  border-radius: 6px;
  display: grid;
  place-items: center;
  overflow: hidden;
  min-height: 440px;
  padding: 6px;
}

.wb-stage {
  position: relative;
  display: inline-block;
  max-width: 100%;
  max-height: 64vh;
  user-select: none;
  touch-action: none;
  line-height: 0;
}

.wb-stage.mode-anchors {
  cursor: crosshair;
}

.wb-stage.mode-coords {
  cursor: cell;
}

.wb-stage-img {
  display: block;
  max-width: 100%;
  max-height: 64vh;
  width: auto;
  height: auto;
  pointer-events: none;
}

.wb-anchor-box {
  position: absolute;
  border: 2px solid #16a34a;
  background: rgba(22, 163, 74, 0.14);
  box-sizing: border-box;
  cursor: pointer;
}

.wb-anchor-box.is-locator {
  border-color: #0798dd;
  background: rgba(7, 152, 221, 0.16);
}

.wb-anchor-box.is-selected {
  border-width: 2.5px;
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.75);
}

.wb-anchor-box.is-drawing {
  border-style: dashed;
  border-color: #f59e0b;
  background: rgba(245, 158, 11, 0.16);
  pointer-events: none;
}

.wb-anchor-tag {
  position: absolute;
  left: -2px;
  top: -20px;
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 11px;
  line-height: 16px;
  color: #fff;
  background: #16a34a;
  white-space: nowrap;
}

.wb-anchor-box.is-locator .wb-anchor-tag {
  background: #0798dd;
}

.wb-match-box {
  position: absolute;
  border: 2px dashed;
  box-sizing: border-box;
  pointer-events: none;
}

.wb-match-box.is-ok {
  border-color: #22c55e;
  background: rgba(34, 197, 94, 0.12);
}

.wb-match-box.is-fail {
  border-color: #ef4444;
  background: rgba(239, 68, 68, 0.14);
}

.wb-match-badge {
  position: absolute;
  right: -2px;
  bottom: -19px;
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 11px;
  line-height: 15px;
  color: #fff;
  background: rgba(15, 23, 42, 0.85);
  white-space: nowrap;
}

.wb-locator-ref {
  position: absolute;
  border: 1.5px dashed rgba(7, 152, 221, 0.75);
  background: rgba(7, 152, 221, 0.06);
  pointer-events: none;
}

.wb-locator-ref-tag {
  position: absolute;
  left: 0;
  top: -18px;
  padding: 0 5px;
  font-size: 11px;
  line-height: 16px;
  border-radius: 3px;
  color: #fff;
  background: rgba(7, 152, 221, 0.85);
  white-space: nowrap;
}

.wb-pin {
  position: absolute;
  transform: translate(-50%, -50%);
  display: inline-flex;
  align-items: center;
  gap: 4px;
  cursor: grab;
  z-index: 4;
}

.wb-pin:active {
  cursor: grabbing;
}

.wb-pin-dot {
  min-width: 22px;
  height: 22px;
  padding: 0 5px;
  border-radius: 11px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  color: #fff;
  background: #334155;
  border: 2px solid #fff;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.45);
}

.wb-pin.is-active .wb-pin-dot {
  background: #0798dd;
  box-shadow: 0 0 0 3px rgba(7, 152, 221, 0.45);
}

.wb-pin.is-unset {
  opacity: 0.45;
}

.wb-pin-label {
  padding: 1px 5px;
  border-radius: 3px;
  font-size: 11px;
  line-height: 15px;
  color: #fff;
  background: rgba(15, 23, 42, 0.8);
  white-space: nowrap;
  pointer-events: none;
}

.wb-hud-pill {
  position: absolute;
  right: 10px;
  top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
  border-radius: 4px;
  font-size: 12px;
  line-height: 1.3;
  color: #fff;
  background: rgba(15, 23, 42, 0.85);
  border-left: 3px solid #22c55e;
  pointer-events: none;
}

.wb-hud-pill.is-fail {
  border-left-color: #ef4444;
}

.wb-empty-stage {
  color: #cbd5e1;
  text-align: center;
  padding: 40px 20px;
}

.wb-empty-actions {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 12px;
}

.wb-canvas-footer {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 8px;
  font-size: 12px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}

.wb-footer-tip {
  margin-left: auto;
  color: #475569;
}

.wb-side-col {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  max-height: 68vh;
}

.wb-side-section {
  padding: 12px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
}

.wb-side-list-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.wb-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 13px;
}

.wb-param-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-top: 10px;
}

.wb-param-row label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #475569;
}

.wb-param-row .el-input-number {
  width: 100%;
}

.wb-side-empty {
  font-size: 12.5px;
  line-height: 1.55;
  color: #64748b;
  padding: 10px 4px;
}

.wb-anchor-list,
.wb-step-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.wb-anchor-card,
.wb-step-card {
  padding: 8px 10px;
  border: 1px solid #dde4ec;
  border-radius: 5px;
  background: #fff;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.wb-anchor-card.is-selected,
.wb-step-card.is-selected {
  border-color: #0798dd;
  background: #f0f9ff;
}

.wb-anchor-card.is-locator {
  border-left: 3px solid #0798dd;
}

.wb-anchor-card-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.wb-anchor-card-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 6px;
  font-size: 11.5px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}

.wb-step-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.wb-step-badge {
  min-width: 22px;
  height: 20px;
  padding: 0 5px;
  border-radius: 10px;
  background: #e2e8f0;
  color: #334155;
  font-size: 11px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.wb-step-card.is-selected .wb-step-badge {
  background: #0798dd;
  color: #fff;
}

.wb-step-title {
  font-size: 13px;
  color: #1e293b;
}

.wb-step-coords {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 5px;
  font-size: 12px;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}

.wb-rel-offset {
  color: #0798dd;
  font-weight: 500;
}

.wb-check-row {
  display: block;
}

.wb-window-rel-banner {
  margin-top: 6px;
  padding: 6px 8px;
  border-radius: 4px;
  background: #eef6fb;
  color: #334155;
  font-size: 12px;
  line-height: 1.45;
}

.wb-test-box {
  font-size: 12px;
}

.wb-score-row {
  display: flex;
  justify-content: space-between;
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
}

.wb-score-row .is-ok {
  color: #16a34a;
  font-weight: 600;
}

.wb-score-row .is-fail {
  color: #dc2626;
  font-weight: 600;
}

.wb-error-text {
  color: #dc2626;
  margin-bottom: 4px;
}

.wb-muted {
  color: #64748b;
  font-size: 12px;
}

.wb-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

@media (max-width: 960px) {
  .wb-body {
    grid-template-columns: 1fr;
  }
  .wb-side-col {
    max-height: none;
  }
}
</style>
