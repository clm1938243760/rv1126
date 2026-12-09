<template>
  <div class="page-shell network-page" v-loading="loading">
    <div class="page-heading">
      <div class="title-with-tip">
        <h1>网络配置</h1>
        <HelpTip content="查看有线网络、连接 Wi-Fi，并配置本机维护热点。" />
      </div>
      <div class="page-actions">
        <el-button :icon="Refresh" @click="loadNetwork(true)">刷新状态</el-button>
        <el-button
          type="primary"
          :icon="Search"
          :loading="scanning"
          :disabled="!wifi.radio_enabled"
          @click="scanNetworks"
        >
          扫描附近网络
        </el-button>
      </div>
    </div>

    <section class="surface network-section wired-section">
      <div class="surface-heading network-section-heading">
        <div class="title-with-tip">
          <h2>有线网络</h2>
          <HelpTip content="设备接入网口状态与有线 IP 配置。" />
        </div>
        <el-tag :type="wired.connected ? 'success' : 'info'" effect="light">
          {{ wired.connected ? "已连接" : "未连接" }}
        </el-tag>
      </div>
      <div class="network-status-row">
        <div><span>网卡</span><strong>{{ wired.device || "-" }}</strong></div>
        <div><span>有线 IP</span><strong>{{ wiredIp || "-" }}</strong></div>
        <div><span>MAC 地址</span><strong>{{ wired.mac || "-" }}</strong></div>
        <div><span>默认网关</span><strong>{{ wired.gateway || "-" }}</strong></div>
        <div><span>接口状态</span><strong>{{ wired.connected ? "链路正常" : "网线未连接" }}</strong></div>
      </div>
      <div class="ipv4-config-panel">
        <div class="ipv4-config-heading">
          <div>
            <div class="title-with-tip">
              <h3>IPv4 地址配置</h3>
              <HelpTip content="修改当前管理网卡后连接会短暂中断；固定 IP 生效后请使用新地址重新访问。" />
            </div>
            <span>当前方式：{{ ipv4ModeLabel(wired.ipv4_mode) }}</span>
          </div>
          <div class="ipv4-heading-actions">
            <el-button
              v-if="wiredIpForm.mode === 'manual'"
              link
              type="primary"
              :icon="MagicStick"
              @click="autoFillIpv4(wiredIpForm, true)"
            >
              自动填写网关和 DNS
            </el-button>
            <el-radio-group v-model="wiredIpForm.mode" size="small" @change="onIpv4ModeChange(wiredIpForm)">
              <el-radio-button value="dhcp">自动获取（DHCP）</el-radio-button>
              <el-radio-button value="manual">固定 IP</el-radio-button>
            </el-radio-group>
          </div>
        </div>
        <div class="ipv4-form-grid">
          <label class="ipv4-field">
            <span>IP 地址</span>
            <el-input
              v-model="wiredIpForm.address"
              :disabled="wiredIpForm.mode === 'dhcp'"
              placeholder="198.51.100.100"
              @blur="autoFillIpv4(wiredIpForm)"
            />
          </label>
          <label class="ipv4-field">
            <span>子网前缀</span>
            <el-select
              v-model="wiredIpForm.prefix_length"
              filterable
              allow-create
              default-first-option
              :reserve-keyword="false"
              :disabled="wiredIpForm.mode === 'dhcp'"
              placeholder="输入或选择，如 /24"
              :filter-method="filterWiredPrefixes"
              @visible-change="resetWiredPrefixFilter"
              @change="onPrefixChange(wiredIpForm, $event)"
            >
              <el-option v-for="item in wiredPrefixOptions" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </label>
          <label class="ipv4-field">
            <span>默认网关</span>
            <el-input v-model="wiredIpForm.gateway" :disabled="wiredIpForm.mode === 'dhcp'" placeholder="198.51.100.1" />
          </label>
          <label class="ipv4-field">
            <span>DNS 服务器</span>
            <el-input v-model="wiredIpForm.dns" :disabled="wiredIpForm.mode === 'dhcp'" placeholder="198.51.100.1, 223.5.5.5" />
          </label>
          <el-button class="ipv4-save" type="primary" :loading="wiredIpSaving" :disabled="!wired.available" @click="saveIpv4('ethernet')">
            保存并应用
          </el-button>
        </div>
      </div>
    </section>

    <section class="surface network-section wifi-section">
      <div class="surface-heading network-section-heading">
        <div class="title-with-tip">
          <h2>Wi-Fi 网络</h2>
          <HelpTip content="有线可用时保持有线网络优先。" />
        </div>
        <el-switch
          v-model="radioEnabled"
          inline-prompt
          active-text="开启"
          inactive-text="关闭"
          :loading="radioLoading"
          :disabled="!wifi.available"
          @change="setRadio"
        />
      </div>

      <el-alert
        v-if="!wifi.available"
        :title="wifi.error || '未检测到可用的 Wi-Fi 设备'"
        type="error"
        :closable="false"
        show-icon
        class="page-alert"
      />

      <div class="wifi-current-strip">
        <div><span>当前网络</span><strong>{{ wifi.connected ? wifi.ssid || wifi.connection : "未连接" }}</strong></div>
        <div><span>Wi-Fi IP</span><strong>{{ wifiIp || "-" }}</strong></div>
        <div><span>信号</span><strong>{{ wifi.connected ? `${wifi.signal}%` : "-" }}</strong></div>
        <div><span>安全类型</span><strong>{{ wifi.security || "-" }}</strong></div>
      </div>

      <el-form ref="formRef" :model="wifiForm" label-position="top" class="network-form">
        <div class="network-form-grid wifi-form-grid">
          <el-form-item label="无线网卡" prop="device" :rules="requiredRules('请选择无线网卡')">
            <el-select v-model="wifiForm.device" :disabled="connecting">
              <el-option
                v-for="item in wifiClientDevices"
                :key="item.device"
                :label="deviceLabel(item)"
                :value="item.device"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="Wi-Fi 名称（SSID）" prop="ssid" :rules="requiredRules('请选择或输入 Wi-Fi 名称')">
            <el-select
              v-model="wifiForm.ssid"
              filterable
              allow-create
              default-first-option
              placeholder="选择附近网络或直接输入"
              :disabled="connecting || !wifi.radio_enabled"
            >
              <el-option v-for="item in networks" :key="item.ssid" :label="networkLabel(item)" :value="item.ssid" />
            </el-select>
          </el-form-item>
          <el-form-item label="Wi-Fi 密码">
            <el-input
              v-model="wifiForm.password"
              type="password"
              show-password
              maxlength="64"
              autocomplete="new-password"
              placeholder="开放网络可不填写"
              :disabled="connecting"
              @keyup.enter="connectWifi"
            />
          </el-form-item>
          <el-form-item label="连接选项" class="compact-switches">
            <el-checkbox v-model="wifiForm.autoconnect">开机自动连接</el-checkbox>
            <el-checkbox v-model="wifiForm.hidden">隐藏网络</el-checkbox>
          </el-form-item>
        </div>
        <div class="connection-actions compact-actions">
          <el-button type="primary" :icon="Link" :loading="connecting" :disabled="!wifi.radio_enabled" @click="connectWifi">
            连接 Wi-Fi
          </el-button>
          <el-button v-if="wifi.connected" :icon="SwitchButton" :loading="disconnecting" @click="disconnectWifi">
            断开连接
          </el-button>
          <el-button v-if="wifi.connected" type="danger" plain :icon="Delete" :loading="forgetting" @click="forgetWifi">
            断开并忘记
          </el-button>
        </div>
      </el-form>

      <div class="ipv4-config-panel" :class="{ 'is-disabled': !wifi.connected }">
        <div class="ipv4-config-heading">
          <div>
            <div class="title-with-tip">
              <h3>Wi-Fi IPv4 地址配置</h3>
              <HelpTip content="此设置只修改当前连接的 Wi-Fi，维护热点地址仍保持 192.168.0.1。" />
            </div>
            <span>{{ wifi.connected ? `当前方式：${ipv4ModeLabel(wifi.ipv4_mode)}` : "连接 Wi-Fi 后可设置" }}</span>
          </div>
          <div class="ipv4-heading-actions">
            <el-button
              v-if="wifiIpForm.mode === 'manual'"
              link
              type="primary"
              :icon="MagicStick"
              :disabled="!wifi.connected"
              @click="autoFillIpv4(wifiIpForm, true)"
            >
              自动填写网关和 DNS
            </el-button>
            <el-radio-group
              v-model="wifiIpForm.mode"
              size="small"
              :disabled="!wifi.connected"
              @change="onIpv4ModeChange(wifiIpForm)"
            >
              <el-radio-button value="dhcp">自动获取（DHCP）</el-radio-button>
              <el-radio-button value="manual">固定 IP</el-radio-button>
            </el-radio-group>
          </div>
        </div>
        <div class="ipv4-form-grid">
          <label class="ipv4-field">
            <span>IP 地址</span>
            <el-input
              v-model="wifiIpForm.address"
              :disabled="!wifi.connected || wifiIpForm.mode === 'dhcp'"
              placeholder="198.51.100.101"
              @blur="autoFillIpv4(wifiIpForm)"
            />
          </label>
          <label class="ipv4-field">
            <span>子网前缀</span>
            <el-select
              v-model="wifiIpForm.prefix_length"
              filterable
              allow-create
              default-first-option
              :reserve-keyword="false"
              :disabled="!wifi.connected || wifiIpForm.mode === 'dhcp'"
              placeholder="输入或选择，如 /24"
              :filter-method="filterWifiPrefixes"
              @visible-change="resetWifiPrefixFilter"
              @change="onPrefixChange(wifiIpForm, $event)"
            >
              <el-option v-for="item in wifiPrefixOptions" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </label>
          <label class="ipv4-field">
            <span>默认网关</span>
            <el-input v-model="wifiIpForm.gateway" :disabled="!wifi.connected || wifiIpForm.mode === 'dhcp'" placeholder="198.51.100.1" />
          </label>
          <label class="ipv4-field">
            <span>DNS 服务器</span>
            <el-input v-model="wifiIpForm.dns" :disabled="!wifi.connected || wifiIpForm.mode === 'dhcp'" placeholder="198.51.100.1, 223.5.5.5" />
          </label>
          <el-button class="ipv4-save" type="primary" :loading="wifiIpSaving" :disabled="!wifi.connected" @click="saveIpv4('wifi')">
            保存并应用
          </el-button>
        </div>
      </div>

      <div class="nearby-heading">
        <h3>附近网络</h3>
        <span>{{ networks.length ? `发现 ${networks.length} 个网络` : "尚未扫描" }}</span>
      </div>
      <el-table
        :data="networks"
        stripe
        height="205"
        highlight-current-row
        size="small"
        class="desktop-only"
        @row-click="selectNetwork"
      >
        <el-table-column label="Wi-Fi 名称" min-width="280">
          <template #default="{ row }">
            <span class="wifi-network-name">
              <el-tag v-if="row.active" type="success" effect="light" size="small">当前</el-tag>
              {{ row.ssid }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="信号" width="190">
          <template #default="{ row }">
            <div class="wifi-signal compact-signal">
              <el-progress :percentage="row.signal" :stroke-width="6" :show-text="false" />
              <span>{{ row.signal }}%</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="频段" width="100">
          <template #default="{ row }">{{ row.frequency >= 5000 ? "5 GHz" : "2.4 GHz" }}</template>
        </el-table-column>
        <el-table-column prop="security" label="安全类型" min-width="170" />
        <el-table-column label="操作" width="90" align="center">
          <template #default="{ row }"><el-button link type="primary" @click.stop="selectNetwork(row)">选择</el-button></template>
        </el-table-column>
        <template #empty><el-empty description="没有扫描结果" :image-size="58" /></template>
      </el-table>
      <div class="mobile-only mobile-network-list">
        <button
          v-for="row in networks"
          :key="`${row.ssid}-${row.frequency}`"
          type="button"
          class="mobile-network-row"
          @click="selectNetwork(row)"
        >
          <span class="mobile-network-name">
            <strong>{{ row.ssid }}</strong>
            <small>{{ row.frequency >= 5000 ? "5 GHz" : "2.4 GHz" }} · {{ row.security }}</small>
          </span>
          <span class="mobile-network-signal">{{ row.signal }}%</span>
          <el-tag v-if="row.active" type="success" effect="light" size="small">当前</el-tag>
        </button>
        <el-empty v-if="networks.length === 0" description="没有扫描结果" :image-size="58" />
      </div>
    </section>

    <section class="surface network-section hotspot-section">
      <div class="surface-heading network-section-heading">
        <div class="title-with-tip">
          <h2>维护热点</h2>
          <HelpTip content="手机或笔记本可连接热点访问本机管理页面。" />
        </div>
        <div class="hotspot-heading-actions">
          <span class="hotspot-clients">已连接 {{ hotspot.clients || 0 }} 台</span>
          <el-switch
            v-model="hotspotEnabled"
            inline-prompt
            active-text="开启"
            inactive-text="关闭"
            :loading="hotspotSwitching"
            :disabled="!hotspot.available"
            @change="switchHotspot"
          />
        </div>
      </div>

      <el-form ref="hotspotFormRef" :model="hotspotForm" label-position="top" class="network-form">
        <div class="network-form-grid hotspot-form-grid">
          <el-form-item label="热点名称（SSID）" prop="ssid" :rules="requiredRules('请输入热点名称')">
            <el-input v-model="hotspotForm.ssid" maxlength="32" />
          </el-form-item>
          <el-form-item label="热点密码">
            <el-input
              v-model="hotspotForm.password"
              type="password"
              show-password
              maxlength="63"
              autocomplete="new-password"
              placeholder="留空表示保持原密码"
            />
          </el-form-item>
          <el-form-item label="开机自启">
            <el-switch v-model="hotspotForm.autostart" inline-prompt active-text="开启" inactive-text="关闭" />
          </el-form-item>
          <el-form-item label="无人连接自动关闭">
            <el-input-number v-model="hotspotForm.idle_timeout_minutes" :min="0" :max="1440" :step="5" controls-position="right" />
            <span class="field-unit">分钟，0 表示不自动关闭</span>
          </el-form-item>
        </div>
        <div class="hotspot-footer">
          <div class="hotspot-meta">
            <span>管理地址 <strong>https://192.168.0.1</strong></span>
            <span>热点网卡 <strong>{{ hotspot.device || "wlan1" }}</strong></span>
            <span>自动关闭 <strong>{{ hotspotIdleText }}</strong></span>
          </div>
          <el-button type="primary" :loading="hotspotSaving" @click="saveHotspot(true)">保存热点配置</el-button>
        </div>
      </el-form>
    </section>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { Delete, Link, MagicStick, Refresh, Search, SwitchButton } from "@element-plus/icons-vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { api, errorMessage } from "@/api/client";
import HelpTip from "@/components/HelpTip.vue";

const formRef = ref();
const hotspotFormRef = ref();
const loading = ref(false);
const scanning = ref(false);
const connecting = ref(false);
const disconnecting = ref(false);
const forgetting = ref(false);
const radioLoading = ref(false);
const hotspotSaving = ref(false);
const hotspotSwitching = ref(false);
const wiredIpSaving = ref(false);
const wifiIpSaving = ref(false);
const radioEnabled = ref(false);
const hotspotEnabled = ref(false);
const hotspotInitialized = ref(false);
const networks = ref([]);
let refreshTimer;

const wired = reactive({
  available: false,
  connected: false,
  device: "",
  addresses: [],
  gateway: "",
  mac: "",
  interfaces: [],
  ipv4_mode: "dhcp",
  configured_address: "",
  prefix_length: 24,
  configured_gateway: "",
  dns: []
});
const wifi = reactive({
  available: false,
  error: "",
  radio_enabled: false,
  devices: [],
  saved_connections: [],
  device: "",
  connected: false,
  connection: "",
  ssid: "",
  addresses: [],
  gateway: "",
  signal: 0,
  security: "",
  frequency: 0,
  autoconnect: false,
  ipv4_mode: "dhcp",
  configured_address: "",
  prefix_length: 24,
  configured_gateway: "",
  dns: []
});
const hotspot = reactive({
  available: false,
  configured: false,
  active: false,
  device: "wlan1",
  ssid: "JVLEI-Gateway",
  address: "192.168.0.1/24",
  autostart: false,
  idle_timeout_minutes: 30,
  clients: 0,
  idle_remaining_seconds: null
});
const wifiForm = reactive({ device: "", ssid: "", password: "", autoconnect: true, hidden: false });
const hotspotForm = reactive({ ssid: "", password: "", autostart: false, idle_timeout_minutes: 30 });
const wiredIpForm = reactive({
  mode: "dhcp",
  address: "",
  prefix_length: 24,
  gateway: "",
  dns: "",
  auto_gateway: "",
  auto_dns: ""
});
const wifiIpForm = reactive({
  mode: "dhcp",
  address: "",
  prefix_length: 24,
  gateway: "",
  dns: "",
  auto_gateway: "",
  auto_dns: ""
});
const wiredIpIdentity = ref("");
const wifiIpIdentity = ref("");
const wiredPrefixQuery = ref("");
const wifiPrefixQuery = ref("");

const preferredPrefixes = [24, 16, 8, 20, 21, 22, 23, 25, 26, 27, 28, 29, 30];
const prefixValues = [
  ...preferredPrefixes,
  ...Array.from({ length: 30 }, (_, index) => index + 1).filter((value) => !preferredPrefixes.includes(value))
];
const prefixOptions = prefixValues.map((value) => {
  return { value, label: `/${value} · ${prefixToMask(value)}` };
});

const wiredIp = computed(() => (wired.addresses?.[0] || "").split("/")[0]);
const wifiIp = computed(() => (wifi.addresses?.[0] || "").split("/")[0]);
const wiredPrefixOptions = computed(() => matchingPrefixOptions(wiredPrefixQuery.value));
const wifiPrefixOptions = computed(() => matchingPrefixOptions(wifiPrefixQuery.value));
const wifiClientDevices = computed(() => {
  const nonHotspot = wifi.devices.filter((item) => !(hotspot.active && item.device === hotspot.device));
  return nonHotspot.length ? nonHotspot : wifi.devices;
});
const hotspotIdleText = computed(() => {
  if (!hotspot.active) return "热点未开启";
  if (!hotspot.idle_timeout_minutes) return "已停用";
  if (hotspot.clients) return "有设备连接，暂停计时";
  const seconds = Number(hotspot.idle_remaining_seconds || 0);
  return `${Math.ceil(seconds / 60)} 分钟后关闭`;
});
const requiredRules = (message) => [{ required: true, message, trigger: "change" }];

function fillIpv4Form(form, status) {
  const runtime = String(status.addresses?.[0] || "");
  const [runtimeAddress, runtimePrefix] = runtime.split("/");
  form.mode = status.ipv4_mode === "manual" ? "manual" : "dhcp";
  form.address = status.configured_address || runtimeAddress || "";
  form.prefix_length = Number(status.prefix_length || runtimePrefix || 24);
  form.gateway = status.configured_gateway || status.gateway || "";
  form.dns = Array.isArray(status.dns) ? status.dns.join(", ") : "";
  form.auto_gateway = form.mode === "dhcp" ? form.gateway : "";
  form.auto_dns = form.mode === "dhcp" ? form.dns : "";
}

function prefixToMask(prefix) {
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return [24, 16, 8, 0].map((shift) => (mask >>> shift) & 255).join(".");
}

function parsePrefix(value) {
  const text = String(value ?? "").trim();
  const numeric = text.replace(/^\//, "");
  if (/^\d{1,2}$/.test(numeric)) {
    const prefix = Number(numeric);
    return prefix >= 1 && prefix <= 30 ? prefix : null;
  }
  return prefixOptions.find((item) => item.label.endsWith(text) || prefixToMask(item.value) === text)?.value ?? null;
}

function matchingPrefixOptions(query) {
  const text = String(query || "").trim().toLowerCase();
  if (!text) return prefixOptions;
  const normalized = text.replace(/^\//, "");
  const exact = [];
  const partial = [];
  prefixOptions.forEach((item) => {
    const prefix = String(item.value);
    const mask = prefixToMask(item.value);
    if (text === `/${prefix}` || normalized === prefix || text === mask) exact.push(item);
    else if (`/${prefix}`.includes(text) || prefix.startsWith(normalized) || mask.includes(text)) partial.push(item);
  });
  return [...exact, ...partial];
}

function filterWiredPrefixes(query) {
  wiredPrefixQuery.value = query;
}

function filterWifiPrefixes(query) {
  wifiPrefixQuery.value = query;
}

function resetWiredPrefixFilter(visible) {
  if (!visible) wiredPrefixQuery.value = "";
}

function resetWifiPrefixFilter(visible) {
  if (!visible) wifiPrefixQuery.value = "";
}

function onPrefixChange(form, value) {
  const prefix = parsePrefix(value);
  if (prefix === null) {
    ElMessage.warning("请输入 /1 至 /30 的子网前缀，或输入对应的子网掩码");
    return;
  }
  form.prefix_length = prefix;
  autoFillIpv4(form);
}

function ipv4ToInteger(address) {
  return address
    .split(".")
    .map(Number)
    .reduce((value, part) => ((value << 8) | part) >>> 0, 0);
}

function integerToIpv4(value) {
  return [24, 16, 8, 0].map((shift) => (value >>> shift) & 255).join(".");
}

function autoFillIpv4(form, force = false) {
  if (form.mode !== "manual" || !isIpv4(form.address)) return;
  const prefix = Number(form.prefix_length);
  if (!Number.isInteger(prefix) || prefix < 1 || prefix > 30) return;

  const address = ipv4ToInteger(form.address.trim());
  const mask = (0xffffffff << (32 - prefix)) >>> 0;
  const network = (address & mask) >>> 0;
  const broadcast = (network | (~mask >>> 0)) >>> 0;
  let gateway = (network + 1) >>> 0;
  if (gateway === address) gateway = (gateway + 1) >>> 0;
  if (gateway >= broadcast) return;

  const generatedGateway = integerToIpv4(gateway);
  const generatedDns = `${generatedGateway}, 223.5.5.5`;
  const canReplaceGateway = force || !form.gateway || form.gateway === form.auto_gateway;
  const canReplaceDns = force || !form.dns || form.dns === form.auto_dns;
  if (canReplaceGateway) form.gateway = generatedGateway;
  if (canReplaceDns) form.dns = generatedDns;
  form.auto_gateway = generatedGateway;
  form.auto_dns = generatedDns;
}

function onIpv4ModeChange(form) {
  if (form.mode === "manual") autoFillIpv4(form);
}

function ipv4ModeLabel(mode) {
  return mode === "manual" ? "固定 IP" : "自动获取（DHCP）";
}

function isIpv4(value) {
  const parts = String(value || "").trim().split(".");
  return parts.length === 4 && parts.every((part) => /^\d{1,3}$/.test(part) && Number(part) >= 0 && Number(part) <= 255);
}

function dnsValues(value) {
  return String(value || "")
    .split(/[\s,;]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function applyNetwork(data) {
  Object.assign(wired, data.ethernet || {});
  Object.assign(wifi, data.wifi || {});
  Object.assign(hotspot, data.hotspot || {});
  radioEnabled.value = Boolean(wifi.radio_enabled);
  hotspotEnabled.value = Boolean(hotspot.active);
  if (!wifiForm.device || !wifiClientDevices.value.some((item) => item.device === wifiForm.device)) {
    wifiForm.device = wifi.device || wifiClientDevices.value[0]?.device || "";
  }
  if (wifi.connected && !wifiForm.ssid) {
    wifiForm.ssid = wifi.ssid || wifi.connection;
    wifiForm.autoconnect = Boolean(wifi.autoconnect);
  }
  if (!hotspotInitialized.value) {
    hotspotForm.ssid = hotspot.ssid;
    hotspotForm.autostart = Boolean(hotspot.autostart);
    hotspotForm.idle_timeout_minutes = Number(hotspot.idle_timeout_minutes ?? 30);
    hotspotInitialized.value = true;
  }
  const nextWiredIdentity = wired.device || "none";
  if (wiredIpIdentity.value !== nextWiredIdentity) {
    fillIpv4Form(wiredIpForm, wired);
    wiredIpIdentity.value = nextWiredIdentity;
  }
  const nextWifiIdentity = wifi.connected ? `${wifi.device}:${wifi.connection}` : "disconnected";
  if (wifiIpIdentity.value !== nextWifiIdentity) {
    fillIpv4Form(wifiIpForm, wifi);
    wifiIpIdentity.value = nextWifiIdentity;
  }
}

async function loadNetwork(showLoading = false) {
  if (showLoading) loading.value = true;
  try {
    const { data } = await api.get("/api/network");
    applyNetwork(data);
  } catch (error) {
    if (showLoading) ElMessage.error(errorMessage(error, "加载网络状态失败"));
  } finally {
    if (showLoading) loading.value = false;
  }
}

async function saveIpv4(interfaceType) {
  const isEthernet = interfaceType === "ethernet";
  const form = isEthernet ? wiredIpForm : wifiIpForm;
  const status = isEthernet ? wired : wifi;
  const saving = isEthernet ? wiredIpSaving : wifiIpSaving;
  const label = isEthernet ? "有线网络" : "Wi-Fi";
  if (!isEthernet && !wifi.connected) {
    ElMessage.warning("请先连接 Wi-Fi，再配置固定地址");
    return;
  }

  const dns = dnsValues(form.dns);
  const prefix = parsePrefix(form.prefix_length);
  if (form.mode === "manual") {
    if (!isIpv4(form.address)) {
      ElMessage.error("请输入有效的固定 IP 地址");
      return;
    }
    if (!isIpv4(form.gateway)) {
      ElMessage.error("请输入有效的默认网关");
      return;
    }
    if (prefix === null) {
      ElMessage.error("子网前缀必须为 /1 至 /30，或对应的子网掩码");
      return;
    }
    if (dns.some((item) => !isIpv4(item))) {
      ElMessage.error("DNS 服务器格式不正确，多个地址请用逗号分隔");
      return;
    }
  }

  if (prefix !== null) form.prefix_length = prefix;
  const destination = form.mode === "manual" ? `${form.address}/${prefix}` : "由网络自动分配";
  try {
    await ElMessageBox.confirm(
      `${label}将切换为“${ipv4ModeLabel(form.mode)}”，地址为 ${destination}。应用时该网卡会短暂断开。`,
      "确认修改 IPv4 配置",
      {
        type: "warning",
        confirmButtonText: "保存并应用",
        cancelButtonText: "取消"
      }
    );
  } catch {
    return;
  }

  saving.value = true;
  try {
    const { data } = await api.put("/api/network/ipv4", {
      interface_type: interfaceType,
      device: status.device,
      mode: form.mode,
      address: form.mode === "manual" ? form.address.trim() : "",
      prefix_length: prefix ?? 24,
      gateway: form.mode === "manual" ? form.gateway.trim() : "",
      dns: form.mode === "manual" ? dns : []
    });
    ElMessage.success("网络配置已保存，约 2 秒后应用");
    window.setTimeout(() => loadNetwork(false), 5000);

    if (data.mode === "manual") {
      const target = new URL(window.location.href);
      target.hostname = data.address;
      try {
        await ElMessageBox.confirm(
          `固定 IP ${data.address} 生效后，可通过 ${target.origin} 继续访问。维护热点地址仍为 https://192.168.0.1。`,
          "配置已保存",
          {
            type: "success",
            confirmButtonText: "打开新地址",
            cancelButtonText: "稍后处理"
          }
        );
        window.setTimeout(() => window.location.assign(target.toString()), 3500);
      } catch {
        // Keep the current page open when another interface still provides connectivity.
      }
    } else {
      await ElMessageBox.alert(
        "DHCP 已保存。重新分配后 IP 可能变化，可从路由器租约或维护热点 https://192.168.0.1 查询新地址。",
        "配置已保存",
        { type: "success", confirmButtonText: "知道了" }
      );
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, "保存 IPv4 配置失败"));
  } finally {
    saving.value = false;
  }
}

async function scanNetworks() {
  if (!wifiForm.device || scanning.value) return;
  scanning.value = true;
  try {
    const { data } = await api.post("/api/wifi/scan", { device: wifiForm.device });
    networks.value = data.networks || [];
  } catch (error) {
    ElMessage.error(errorMessage(error, "扫描 Wi-Fi 失败"));
  } finally {
    scanning.value = false;
  }
}

async function setRadio(value) {
  if (radioLoading.value) return;
  if (!value && (wifi.connected || hotspot.active)) {
    try {
      await ElMessageBox.confirm("关闭 Wi-Fi 会断开无线网络和维护热点。", "关闭 Wi-Fi", {
        type: "warning",
        confirmButtonText: "确认关闭",
        cancelButtonText: "取消"
      });
    } catch {
      radioEnabled.value = wifi.radio_enabled;
      return;
    }
  }
  radioLoading.value = true;
  try {
    await api.post("/api/wifi/radio", { enabled: Boolean(value) });
    if (!value) networks.value = [];
    await loadNetwork();
    if (value) await scanNetworks();
    ElMessage.success(value ? "Wi-Fi 已开启" : "Wi-Fi 已关闭");
  } catch (error) {
    radioEnabled.value = wifi.radio_enabled;
    ElMessage.error(errorMessage(error, "设置 Wi-Fi 状态失败"));
  } finally {
    radioLoading.value = false;
  }
}

async function connectWifi() {
  const valid = await formRef.value?.validate().catch(() => false);
  if (!valid || connecting.value) return;
  connecting.value = true;
  try {
    const { data } = await api.post("/api/wifi/connect", {
      device: wifiForm.device,
      ssid: wifiForm.ssid,
      password: wifiForm.password,
      autoconnect: wifiForm.autoconnect,
      hidden: wifiForm.hidden
    });
    wifiForm.password = "";
    ElMessage.success(`已连接 ${data.ssid || wifiForm.ssid}`);
    await loadNetwork();
  } catch (error) {
    ElMessage.error(errorMessage(error, "连接 Wi-Fi 失败"));
  } finally {
    connecting.value = false;
  }
}

async function disconnectWifi() {
  disconnecting.value = true;
  try {
    await api.post("/api/wifi/disconnect", { device: wifi.device });
    await loadNetwork();
    ElMessage.success("Wi-Fi 已断开，自动连接配置仍然保留");
  } catch (error) {
    ElMessage.error(errorMessage(error, "断开 Wi-Fi 失败"));
  } finally {
    disconnecting.value = false;
  }
}

async function forgetWifi() {
  const connection = wifi.connection;
  try {
    await ElMessageBox.confirm(`将断开并删除“${wifi.ssid || connection}”的保存密码。`, "忘记 Wi-Fi", {
      type: "warning",
      confirmButtonText: "断开并忘记",
      cancelButtonText: "取消"
    });
  } catch {
    return;
  }
  forgetting.value = true;
  try {
    await api.post("/api/wifi/forget", { connection });
    wifiForm.password = "";
    await loadNetwork();
    ElMessage.success("已删除保存的 Wi-Fi 配置");
  } catch (error) {
    ElMessage.error(errorMessage(error, "忘记 Wi-Fi 失败"));
  } finally {
    forgetting.value = false;
  }
}

async function saveHotspot(showMessage) {
  const valid = await hotspotFormRef.value?.validate().catch(() => false);
  if (!valid || hotspotSaving.value) return false;
  hotspotSaving.value = true;
  try {
    const { data } = await api.put("/api/hotspot/config", {
      ssid: hotspotForm.ssid,
      password: hotspotForm.password,
      autostart: hotspotForm.autostart,
      idle_timeout_minutes: hotspotForm.idle_timeout_minutes
    });
    hotspotForm.password = "";
    Object.assign(hotspot, data);
    hotspotInitialized.value = false;
    await loadNetwork();
    if (showMessage) ElMessage.success("热点配置已保存");
    return true;
  } catch (error) {
    ElMessage.error(errorMessage(error, "保存热点配置失败"));
    return false;
  } finally {
    hotspotSaving.value = false;
  }
}

async function switchHotspot(value) {
  if (hotspotSwitching.value) return;
  hotspotSwitching.value = true;
  try {
    if (value && !(await saveHotspot(false))) {
      hotspotEnabled.value = hotspot.active;
      return;
    }
    await api.post("/api/hotspot/switch", { enabled: Boolean(value) });
    await loadNetwork();
    ElMessage.success(value ? "维护热点已开启" : "维护热点已关闭");
  } catch (error) {
    hotspotEnabled.value = hotspot.active;
    ElMessage.error(errorMessage(error, value ? "开启热点失败" : "关闭热点失败"));
  } finally {
    hotspotSwitching.value = false;
  }
}

function selectNetwork(row) {
  wifiForm.ssid = row.ssid;
  wifiForm.hidden = false;
}

function networkLabel(item) {
  const band = item.frequency >= 5000 ? "5G" : "2.4G";
  return `${item.ssid} · ${item.signal}% · ${band} · ${item.security}`;
}

function deviceLabel(item) {
  if (hotspot.active && item.device === hotspot.device) {
    return `${item.device} · 热点中（连接将关闭热点）`;
  }
  if (item.state === "unmanaged") {
    return `${item.device} · 未托管`;
  }
  return `${item.device} · ${item.state === "connected" ? "已连接" : "未连接"}`;
}

onMounted(async () => {
  await loadNetwork(true);
  if (wifi.available && wifi.radio_enabled) await scanNetworks();
  refreshTimer = window.setInterval(() => {
    if (!connecting.value && !scanning.value) loadNetwork(false);
  }, 10000);
});

onBeforeUnmount(() => window.clearInterval(refreshTimer));
</script>
