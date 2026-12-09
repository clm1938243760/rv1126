<template>
  <div class="gateway-shell">
    <header class="gateway-header">
      <button
        class="mobile-menu-button"
        type="button"
        aria-label="打开导航菜单"
        @click="mobileNavOpen = true"
      >
        <el-icon><Menu /></el-icon>
      </button>
      <div class="brand">
        <div class="brand-mark">
          <img src="@/assets/images/jvlei-logo-white.svg" alt="" />
          <span>
            <b>聚垒科技</b>
            <small>JVLEI.COM</small>
          </span>
        </div>
        <span class="brand-divider"></span>
        <strong class="brand-title">设备接入采集盒配置系统</strong>
      </div>
      <el-dropdown trigger="click" @command="handleUserCommand">
        <button class="account-button" type="button">
          <span class="account-avatar"><UserFilled /></span>
          <span class="account-name">{{ session.username }}</span>
          <ArrowDown class="account-arrow" />
        </button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="logout">
              <el-icon><SwitchButton /></el-icon>
              退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </header>

    <div class="gateway-body">
      <aside class="gateway-sidebar">
        <div class="sidebar-title">
          <span>报告采集设备</span>
          <ArrowUp class="sidebar-arrow" />
        </div>
        <nav class="sidebar-nav">
          <router-link v-for="item in navigation" :key="item.path" :to="item.path">
            <component :is="item.icon" />
            <span>{{ item.label }}</span>
          </router-link>
        </nav>
        <div class="sidebar-section">运行状态</div>
        <div class="sidebar-health">
          <span class="health-dot"></span>
          设备服务运行中
        </div>
      </aside>

      <section class="gateway-workspace">
        <div class="gateway-tabs">
          <div class="gateway-tabs-scroll">
            <div
              v-for="item in openedTabItems"
              :key="item.path"
              class="gateway-tab-item"
              :class="{ 'is-active': route.path === item.path }"
              @click="router.push(item.path)"
            >
              <span class="gateway-tab-label">{{ item.label }}</span>
              <button
                v-if="openedTabItems.length > 1"
                type="button"
                class="gateway-tab-close"
                :aria-label="`关闭${item.label}`"
                @click.stop="closeTab(item.path)"
              >
                <el-icon :size="12"><Close /></el-icon>
              </button>
            </div>
          </div>
          <el-dropdown
            v-if="openedTabItems.length > 1"
            trigger="click"
            class="gateway-tabs-menu"
            @command="handleTabCommand"
          >
            <button type="button" class="gateway-tabs-menu-btn" aria-label="标签操作">
              <el-icon :size="14"><ArrowDown /></el-icon>
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="close-others">关闭其他标签</el-dropdown-item>
                <el-dropdown-item command="close-right" :disabled="!hasRightTabs">关闭右侧标签</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
        <main ref="contentRef" class="gateway-content">
          <router-view />
        </main>
      </section>
    </div>

    <el-drawer
      v-model="mobileNavOpen"
      direction="ltr"
      size="82%"
      :with-header="false"
      class="mobile-nav-drawer"
    >
      <div class="mobile-nav-panel">
        <div class="mobile-nav-heading">
          <div>
            <strong>报告采集设备</strong>
            <span>设备接入采集盒配置系统</span>
          </div>
          <button type="button" aria-label="关闭导航菜单" @click="mobileNavOpen = false">
            <el-icon><Close /></el-icon>
          </button>
        </div>
        <nav class="sidebar-nav mobile-nav-list">
          <router-link
            v-for="item in navigation"
            :key="item.path"
            :to="item.path"
            @click="mobileNavOpen = false"
          >
            <component :is="item.icon" />
            <span>{{ item.label }}</span>
          </router-link>
        </nav>
        <div class="mobile-nav-health">
          <span class="health-dot"></span>
          设备服务运行中
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<script setup>
import {
  ArrowDown,
  ArrowUp,
  Clock,
  Close,
  Coin,
  Connection,
  Document,
  Download,
  Menu,
  Printer,
  Setting,
  SwitchButton,
  UserFilled
} from "@element-plus/icons-vue";
import { computed, nextTick, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useSessionStore } from "@/stores/session";

const router = useRouter();
const route = useRoute();
const session = useSessionStore();
const mobileNavOpen = ref(false);
const contentRef = ref(null);
const OPENED_TABS_KEY = "gmp.opened_tabs";

const navigation = [
  { path: "/config", label: "配置管理", icon: Setting },
  { path: "/recognition", label: "识别录入", icon: Document },
  { path: "/reports", label: "报告日志", icon: Document },
  { path: "/printer", label: "模拟打印配置", icon: Printer },
  { path: "/physical-printer", label: "实体打印机配置", icon: Printer },
  { path: "/drivers", label: "实体打印驱动", icon: Printer },
  { path: "/msc", label: "模拟U盘配置", icon: Coin },
  { path: "/wifi", label: "网络配置", icon: Connection },
  { path: "/maintenance", label: "存储与清理", icon: Clock },
  { path: "/update", label: "软件升级", icon: Download }
];

const navByPath = new Map(navigation.map((item) => [item.path, item]));

function loadInitialTabs() {
  let saved = [];
  try {
    const raw = sessionStorage.getItem(OPENED_TABS_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    if (Array.isArray(parsed)) {
      saved = parsed.filter((path) => navByPath.has(path));
    }
  } catch {
    saved = [];
  }
  const current = navByPath.has(route.path) ? route.path : "/config";
  if (!saved.includes(current)) {
    saved.push(current);
  }
  return saved.length ? saved : [current];
}

const openedTabs = ref(loadInitialTabs());

const openedTabItems = computed(() =>
  openedTabs.value.map((path) => navByPath.get(path)).filter(Boolean)
);

const hasRightTabs = computed(() => {
  const idx = openedTabs.value.indexOf(route.path);
  return idx >= 0 && idx < openedTabs.value.length - 1;
});

function persistTabs() {
  try {
    sessionStorage.setItem(OPENED_TABS_KEY, JSON.stringify(openedTabs.value));
  } catch {
    // ignore storage errors
  }
}

function ensureTab(path) {
  if (!navByPath.has(path)) return;
  if (!openedTabs.value.includes(path)) {
    openedTabs.value = [...openedTabs.value, path];
    persistTabs();
  }
}

function closeTab(path) {
  if (openedTabs.value.length <= 1) return;
  const idx = openedTabs.value.indexOf(path);
  if (idx < 0) return;
  const next = openedTabs.value.filter((p) => p !== path);
  openedTabs.value = next;
  persistTabs();
  if (route.path === path) {
    const target = next[Math.max(0, idx - 1)] || next[0];
    if (target) router.push(target);
  }
}

function handleTabCommand(command) {
  if (command === "close-others") {
    const keep = navByPath.has(route.path) ? route.path : openedTabs.value[0];
    openedTabs.value = keep ? [keep] : [];
    persistTabs();
  } else if (command === "close-right") {
    const idx = openedTabs.value.indexOf(route.path);
    if (idx >= 0) {
      openedTabs.value = openedTabs.value.slice(0, idx + 1);
      persistTabs();
    }
  }
}

watch(
  () => route.path,
  (path) => {
    ensureTab(path);
  },
  { immediate: true }
);

watch(
  () => route.fullPath,
  async () => {
    await nextTick();
    contentRef.value?.scrollTo({ top: 0, left: 0 });
  }
);

async function handleUserCommand(command) {
  if (command === "logout") {
    await session.logout();
    router.replace("/login");
  }
}
</script>
