<template>
  <el-dialog :model-value="true" title="录入坐标确定" width="min(540px, 94vw)" append-to-body
    :close-on-click-modal="false" @update:model-value="close" @opened="verify">
    <p class="coordinate-note">看着目标电脑的屏幕，拖动控制区把鼠标移到输入框。这里仅移动鼠标，不点击或填写。</p>
    <p class="coordinate-note">建议用手机或另一台电脑打开此页，避免在目标电脑上拖动时两个鼠标互相干扰。</p>
    <div class="position"><strong>X {{ point.x }}　Y {{ point.y }}</strong><span>目标屏幕：{{ width }} × {{ height }}</span></div>
    <div class="pointer-pad" :class="{ dragging: dragging, unavailable: disabled }" tabindex="0"
      aria-label="鼠标控制区，可拖动或按方向键微调" :aria-disabled="disabled"
      @pointerdown="startDrag" @pointermove="drag" @pointerup="endDrag"
      @pointercancel="endDrag" @lostpointercapture="endDrag" @keydown="arrowKey">
      <strong>按住拖动鼠标</strong><span>松手停止 · 方向键每次微调 1 像素</span>
    </div>
    <div class="nudge-controls" aria-label="单像素微调">
      <el-button :disabled="disabled" aria-label="左移 1 像素" @click="nudge(-1, 0)">←</el-button>
      <el-button :disabled="disabled" aria-label="上移 1 像素" @click="nudge(0, -1)">↑</el-button>
      <el-button :disabled="disabled" aria-label="下移 1 像素" @click="nudge(0, 1)">↓</el-button>
      <el-button :disabled="disabled" aria-label="右移 1 像素" @click="nudge(1, 0)">→</el-button>
      <el-button :disabled="disabled || pending" @click="verify">验证位置</el-button>
    </div>
    <p class="coordinate-status" :class="{ 'has-error': error || disabled }" aria-live="polite">
      {{ disabled ? '识别或填写正在进行，请完成后再定位。' : error || (pending ? '正在移动鼠标…' : atCurrentPoint ? '已发送当前坐标，请在目标屏幕确认位置。' : '等待位置验证。') }}
    </p>
    <template #footer>
      <el-button @click="close(false)">取消</el-button>
      <el-button type="primary" :disabled="disabled || pending || dragging || !atCurrentPoint || !!error" @click="confirm">采用此坐标</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { api, errorMessage } from '@/api/client';

const props = defineProps({
  width: { type: Number, required: true },
  height: { type: Number, required: true },
  initialX: { type: Number, default: 0 },
  initialY: { type: Number, default: 0 },
  disabled: Boolean,
});
const emit = defineEmits(['cancel', 'confirm']);
const clamp = (value, boundary) => Math.max(0, Math.min(boundary - 1, value));
const point = ref({ x: Math.round(clamp(props.initialX, props.width)), y: Math.round(clamp(props.initialY, props.height)) });
const verified = ref(null), pending = ref(false), error = ref(''), dragging = ref(false);
const atCurrentPoint = computed(() => verified.value?.x === point.value.x && verified.value?.y === point.value.y);
const moveInterval = 90;
let timer = null, lastSent = -Infinity, pointer = null, closed = false;

function schedule() {
  if (closed || props.disabled || pending.value || timer !== null) return;
  timer = setTimeout(send, Math.max(0, moveInterval - (performance.now() - lastSent)));
}

async function send() {
  timer = null;
  if (closed || props.disabled) return;
  const requested = { ...point.value };
  lastSent = performance.now();
  pending.value = true;
  verified.value = null;
  try {
    const { data } = await api.post('/api/recognition/mouse-preview', {
      ...requested, width: props.width, height: props.height,
    }, { timeout: 3000 });
    if (data.ok !== true || data.x !== requested.x || data.y !== requested.y) throw new Error('未收到坐标确认');
    if (!closed && !props.disabled) verified.value = requested;
  } catch (failure) {
    if (!closed) error.value = errorMessage(failure, '移动失败，请点击验证位置重试');
  } finally {
    pending.value = false;
    if (!closed && !error.value && !atCurrentPoint.value) schedule();
  }
}

function verify() {
  error.value = '';
  verified.value = null;
  schedule();
}

function update(x, y) {
  const next = { x: Math.round(clamp(x, props.width)), y: Math.round(clamp(y, props.height)) };
  if (next.x === point.value.x && next.y === point.value.y) return;
  point.value = next;
  if (!error.value) schedule();
}

function startDrag(event) {
  if (props.disabled || pointer || event.button !== 0) return;
  const pad = event.currentTarget;
  const bounds = pad.getBoundingClientRect();
  pad.focus();
  pad.setPointerCapture(event.pointerId);
  pointer = {
    id: event.pointerId, clientX: event.clientX, clientY: event.clientY,
    ...point.value, gainX: props.width / Math.max(1, bounds.width), gainY: props.height / Math.max(1, bounds.height),
  };
  error.value = '';
  dragging.value = true;
}

function drag(event) {
  if (props.disabled || !pointer || pointer.id !== event.pointerId) return;
  pointer.x = clamp(pointer.x + (event.clientX - pointer.clientX) * pointer.gainX, props.width);
  pointer.y = clamp(pointer.y + (event.clientY - pointer.clientY) * pointer.gainY, props.height);
  pointer.clientX = event.clientX;
  pointer.clientY = event.clientY;
  update(pointer.x, pointer.y);
}

function endDrag(event) {
  if (pointer?.id !== event.pointerId) return;
  pointer = null;
  dragging.value = false;
}

function nudge(dx, dy) {
  if (props.disabled) return;
  error.value = '';
  update(point.value.x + dx, point.value.y + dy);
  if (!atCurrentPoint.value) schedule();
}

function arrowKey(event) {
  const steps = { ArrowLeft: [-1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowRight: [1, 0] };
  if (!steps[event.key]) return;
  event.preventDefault();
  nudge(...steps[event.key]);
}

function stop() {
  clearTimeout(timer);
  timer = null;
  pointer = null;
  dragging.value = false;
}

function close(open) {
  if (!open) emit('cancel');
}

function confirm() {
  if (!props.disabled && !pending.value && !dragging.value && !error.value && atCurrentPoint.value) {
    emit('confirm', { ...point.value });
  }
}

watch(() => props.disabled, (disabled) => {
  if (disabled) {
    stop();
    verified.value = null;
  }
});
onBeforeUnmount(() => { closed = true; stop(); });
</script>

<style scoped>
.coordinate-note { margin: 0 0 14px; line-height: 1.6; }
.position { display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; font-variant-numeric: tabular-nums; }
.pointer-pad { display: grid; place-content: center; gap: 8px; text-align: center; min-height: 180px; padding: 12px; border: 1px dashed var(--el-border-color-darker); border-radius: 8px; background: var(--el-fill-color-light); cursor: grab; touch-action: none; user-select: none; }
.pointer-pad:focus-visible { outline: 2px solid var(--el-color-primary); outline-offset: 2px; }
.pointer-pad.dragging { cursor: grabbing; border-color: var(--el-color-primary); }
.pointer-pad.unavailable { cursor: not-allowed; }
.nudge-controls { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
.nudge-controls .el-button { margin-left: 0; }
.coordinate-status { min-height: 1.5em; margin: 10px 0 0; }
.has-error { color: var(--el-color-danger); }
</style>
