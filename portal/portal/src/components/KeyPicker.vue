<template>
  <div ref="rootEl" class="key-picker" :class="{ 'is-hotkey': hotkey }">
    <el-select
      v-if="hotkey"
      :model-value="modifiers"
      multiple
      collapse-tags
      collapse-tags-tooltip
      size="small"
      :disabled="disabled"
      placeholder="修饰键"
      class="key-picker-mods"
      @update:model-value="emit('update:modifiers', $event)"
    >
      <el-option v-for="m in modifierOptions" :key="m.value" :label="m.label" :value="m.value" />
    </el-select>

    <el-select
      :model-value="normalizedValue"
      size="small"
      filterable
      :disabled="disabled"
      placeholder="选择按键"
      class="key-picker-select"
      @update:model-value="emit('update:modelValue', $event)"
    >
      <el-option-group v-for="group in keyGroups" :key="group.label" :label="group.label">
        <el-option v-for="item in group.options" :key="item.value" :label="item.label" :value="item.value" />
      </el-option-group>
    </el-select>

    <el-button
      size="small"
      :type="listening ? 'warning' : 'default'"
      :plain="!listening"
      :disabled="disabled"
      class="key-picker-listen"
      :title="listening ? '按下任意键盘按键即可自动匹配，再次点击取消' : '点击后直接按下键盘按键自动匹配'"
      @click.stop="toggleListen"
    >
      {{ listenLabel }}
    </el-button>
  </div>
</template>

<script setup>
import { computed, onUnmounted, ref } from "vue";
import { ElMessage } from "element-plus";

const props = defineProps({
  modelValue: { type: String, default: "tab" },
  modifiers: { type: Array, default: () => [] },
  hotkey: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
});

const emit = defineEmits(["update:modelValue", "update:modifiers"]);

const rootEl = ref(null);
const listening = ref(false);
const pendingMods = ref([]);

const modifierOptions = [
  { value: "ctrl", label: "Ctrl" },
  { value: "shift", label: "Shift" },
  { value: "alt", label: "Alt" },
  { value: "win", label: "Win" },
];

const keyGroups = [
  {
    label: "常用控制键",
    options: [
      { value: "enter", label: "Enter (回车)" },
      { value: "tab", label: "Tab" },
      { value: "esc", label: "Esc (退出)" },
      { value: "space", label: "Space (空格)" },
      { value: "backspace", label: "Backspace (退格)" },
      { value: "delete", label: "Delete (删除)" },
      { value: "insert", label: "Insert (插入)" },
    ],
  },
  {
    label: "方向与翻页",
    options: [
      { value: "up", label: "↑ Up (上)" },
      { value: "down", label: "↓ Down (下)" },
      { value: "left", label: "← Left (左)" },
      { value: "right", label: "→ Right (右)" },
      { value: "home", label: "Home" },
      { value: "end", label: "End" },
      { value: "pageup", label: "PageUp" },
      { value: "pagedown", label: "PageDown" },
    ],
  },
  {
    label: "功能键",
    options: Array.from({ length: 12 }, (_, idx) => ({
      value: `f${idx + 1}`,
      label: `F${idx + 1}`,
    })),
  },
  {
    label: "字母键",
    options: "abcdefghijklmnopqrstuvwxyz".split("").map((ch) => ({
      value: ch,
      label: ch.toUpperCase(),
    })),
  },
  {
    label: "数字与符号",
    options: [
      ..."0123456789".split("").map((d) => ({ value: d, label: d })),
      { value: "-", label: "-" },
      { value: "=", label: "=" },
      { value: "[", label: "[" },
      { value: "]", label: "]" },
      { value: "\\", label: "\\" },
      { value: ";", label: ";" },
      { value: "'", label: "'" },
      { value: "`", label: "`" },
      { value: ",", label: "," },
      { value: ".", label: "." },
      { value: "/", label: "/" },
    ],
  },
];

const CODE_TO_KEY = {
  Enter: "enter",
  NumpadEnter: "enter",
  Tab: "tab",
  Escape: "esc",
  Backspace: "backspace",
  Delete: "delete",
  Insert: "insert",
  Space: "space",
  ArrowUp: "up",
  ArrowDown: "down",
  ArrowLeft: "left",
  ArrowRight: "right",
  Home: "home",
  End: "end",
  PageUp: "pageup",
  PageDown: "pagedown",
  Minus: "-",
  Equal: "=",
  BracketLeft: "[",
  BracketRight: "]",
  Backslash: "\\",
  Semicolon: ";",
  Quote: "'",
  Backquote: "`",
  Comma: ",",
  Period: ".",
  Slash: "/",
};

const MODIFIER_KEYS = new Set(["Control", "Shift", "Alt", "Meta"]);

const normalizedValue = computed(() => {
  const raw = String(props.modelValue || "").trim().toLowerCase();
  if (raw === "escape") return "esc";
  return raw;
});

const listenLabel = computed(() => {
  if (!listening.value) return "按下匹配";
  if (props.hotkey && pendingMods.value.length) {
    return `${pendingMods.value.map((m) => m.toUpperCase()).join("+")}+...`;
  }
  return "请按键...";
});

function eventToKeyName(event) {
  const code = event.code || "";
  if (CODE_TO_KEY[code]) return CODE_TO_KEY[code];
  if (/^F([1-9]|1[0-2])$/.test(code)) return code.toLowerCase();
  if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
  if (/^Digit[0-9]$/.test(code)) return code.slice(5);
  if (/^Numpad[0-9]$/.test(code)) return code.slice(6);

  const key = String(event.key || "").toLowerCase();
  if (key === " ") return "space";
  if (key === "escape") return "esc";
  if (key.startsWith("arrow")) return key.slice(5);
  if (/^[a-z0-9\-=[\]\\;',./`]$/.test(key)) return key;
  if (["enter", "tab", "backspace", "delete", "insert", "home", "end", "pageup", "pagedown"].includes(key)) {
    return key;
  }
  if (/^f([1-9]|1[0-2])$/.test(key)) return key;
  return "";
}

function currentModifiers(event) {
  const mods = [];
  if (event.ctrlKey) mods.push("ctrl");
  if (event.shiftKey) mods.push("shift");
  if (event.altKey) mods.push("alt");
  if (event.metaKey) mods.push("win");
  return mods;
}

function handleKeydown(event) {
  if (!listening.value) return;
  event.preventDefault();
  event.stopPropagation();
  if (MODIFIER_KEYS.has(event.key)) {
    pendingMods.value = currentModifiers(event);
    return;
  }
  const mapped = eventToKeyName(event);
  if (!mapped) {
    ElMessage.warning(`不支持按键「${event.key || event.code}」，请改用下拉选择`);
    return;
  }
  emit("update:modelValue", mapped);
  if (props.hotkey) {
    emit("update:modifiers", currentModifiers(event));
  }
  stopListen();
}

function handleKeyup(event) {
  if (!listening.value) return;
  if (MODIFIER_KEYS.has(event.key)) {
    pendingMods.value = currentModifiers(event);
  }
}

function handleOutsideClick(event) {
  if (!listening.value) return;
  if (rootEl.value && !rootEl.value.contains(event.target)) {
    stopListen();
  }
}

function stopListen() {
  if (!listening.value) return;
  listening.value = false;
  pendingMods.value = [];
  window.removeEventListener("keydown", handleKeydown, true);
  window.removeEventListener("keyup", handleKeyup, true);
  window.removeEventListener("mousedown", handleOutsideClick, true);
  window.removeEventListener("blur", stopListen);
}

function toggleListen() {
  if (listening.value) {
    stopListen();
    return;
  }
  listening.value = true;
  pendingMods.value = [];
  window.addEventListener("keydown", handleKeydown, true);
  window.addEventListener("keyup", handleKeyup, true);
  window.addEventListener("mousedown", handleOutsideClick, true);
  window.addEventListener("blur", stopListen);
}

onUnmounted(stopListen);
</script>

<style scoped lang="scss">
.key-picker {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  width: 100%;
}

.key-picker-mods {
  width: 118px;
  flex-shrink: 0;
}

.key-picker-select {
  width: 132px;
  flex: 1 1 116px;
  min-width: 110px;
}

.key-picker-listen {
  flex-shrink: 0;
  padding: 5px 8px;
}
</style>
