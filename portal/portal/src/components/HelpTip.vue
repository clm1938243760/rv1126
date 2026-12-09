<template>
  <el-tooltip
    effect="dark"
    :placement="placement"
    :show-after="100"
    :popper-style="popperStyle"
  >
    <template #content>
      <div class="help-tip-content">
        <slot>{{ content }}</slot>
      </div>
    </template>
    <span class="help-tip-trigger" tabindex="0" role="button" :aria-label="ariaLabel">
      <el-icon :size="size"><QuestionFilled /></el-icon>
    </span>
  </el-tooltip>
</template>

<script setup>
import { QuestionFilled } from "@element-plus/icons-vue";
import { computed } from "vue";

const props = defineProps({
  content: { type: String, default: "" },
  placement: { type: String, default: "top" },
  maxWidth: { type: Number, default: 340 },
  size: { type: Number, default: 15 },
  ariaLabel: { type: String, default: "查看说明" }
});

const popperStyle = computed(() => ({
  maxWidth: `${props.maxWidth}px`
}));
</script>

<style scoped>
.help-tip-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-left: 6px;
  color: #8c9aa8;
  cursor: help;
  vertical-align: middle;
  transition: color 0.15s ease;
  line-height: 1;
}

.help-tip-trigger:hover,
.help-tip-trigger:focus-visible {
  color: var(--primary, #0798dd);
  outline: none;
}

.help-tip-content {
  line-height: 1.55;
  white-space: pre-line;
  font-size: 12.5px;
}
</style>
