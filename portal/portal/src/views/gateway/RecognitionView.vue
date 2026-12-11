<template>
  <div class="page-shell recognition-page" v-loading="loading">
    <div class="page-heading">
      <div class="title-with-tip">
        <h1>识别录入</h1>
        <HelpTip content="支持「摄像头 OCR」「摄像头轮询扫码」「扫码枪直接扫码」三种并列获取方式。两种扫码模式共用查询接口、字段映射与录入规则，三种模式共用设备屏幕校验与 USB HID 键盘鼠标输出。" />
      </div>
      <div class="page-actions">
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
      </div>
    </div>

    <section class="surface business-controls" v-if="draft">
      <div class="controls-left">
        <label class="ctrl-item">
          <span>报告上传</span>
          <el-switch v-model="draft.report_enabled" @change="saveReportSwitch" />
        </label>
        <label class="ctrl-item">
          <span>识别录入</span>
          <el-switch v-model="draft.enabled" @change="saveRecognitionSwitch" />
        </label>
        <label class="ctrl-item">
          <span>摄像头预览</span>
          <el-switch v-model="draft.preview_enabled" @change="savePreviewSwitch" />
        </label>
        <div class="ctrl-divider" />
        <label class="ctrl-item">
          <span>获取方式</span>
          <el-radio-group
            :model-value="draft.source_mode"
            size="small"
            :disabled="status.phase === 'entering'"
            @change="saveSourceMode"
          >
            <el-radio-button value="ocr">摄像头 OCR</el-radio-button>
            <el-radio-button value="qr_api">摄像头轮询扫码</el-radio-button>
            <el-radio-button value="hid_scanner">扫码枪直接扫码</el-radio-button>
          </el-radio-group>
        </label>
      </div>
      <div class="controls-right">
        <el-tag :type="status.phase === 'exception' ? 'danger' : status.phase === 'waiting_entry' ? 'warning' : 'success'" effect="light">
          {{ phaseLabel }}
        </el-tag>
        <span v-if="reasonText" class="reason-text">{{ reasonText }}</span>
      </div>
    </section>

    <el-tabs v-if="draft" v-model="tab" class="recognition-tabs">
      <el-tab-pane :label="isHidScannerMode ? '扫码枪状态' : '实时画面'" name="live">
        <section class="surface live-grid">
          <div v-if="isHidScannerMode" class="hid-scanner-panel">
            <div class="section-title">
              <div class="title-with-tip">
                <h2>HID 扫码枪状态</h2>
                <HelpTip content="扫码枪扫到条码或二维码后立即触发接口查询并获取患者信息，不依赖摄像头，与「摄像头轮询扫码」共用查询设置、字段配置与录入规则。" />
              </div>
              <div class="inline-actions">
                <el-tag :type="hidScannerTagType" effect="light" size="small">{{ hidScannerStatusText }}</el-tag>
                <el-button size="small" :loading="hidScannerLoading" @click="loadHidScanners">刷新设备</el-button>
              </div>
            </div>

            <div class="hid-scanner-device-row">
              <span class="hid-scanner-label">扫码枪设备</span>
              <el-select
                :model-value="draft.hid_scanner?.device || 'auto'"
                size="small"
                :disabled="status.phase === 'entering'"
                class="hid-scanner-select"
                @change="saveHidScannerDevice"
              >
                <el-option label="自动检测（推荐，自动排除确认键）" value="auto" />
                <el-option
                  v-for="dev in hidScannerDevices"
                  :key="dev.by_id || dev.path"
                  :label="`${dev.name} (${dev.path})`"
                  :value="dev.by_id || dev.path"
                />
              </el-select>
            </div>

            <div class="hid-scanner-meta">
              <div class="hid-meta-item">
                <span class="muted-text">当前设备</span>
                <strong>{{ status.hid_scanner?.device_name || "未连接" }}</strong>
                <code v-if="status.hid_scanner?.device" class="field-path-sub">{{ status.hid_scanner.device }}</code>
              </div>
              <div class="hid-meta-item">
                <span class="muted-text">最近扫码</span>
                <strong>{{ status.hid_scanner?.last_code || "暂无扫码记录" }}</strong>
                <span v-if="status.hid_scanner?.scan_count" class="muted-text">累计 {{ status.hid_scanner.scan_count }} 次</span>
              </div>
            </div>

            <el-alert
              v-if="status.hid_scanner?.connection === 'disconnected'"
              :title="status.hid_scanner?.error || '未检测到 USB HID 扫码枪，请检查扫码枪 USB 连接'"
              type="warning"
              :closable="false"
              show-icon
              class="live-alert"
            />
            <el-alert
              v-else
              title="扫码枪已就绪：直接扫描患者条码或二维码即可自动查询，核对无误后按确认键录入。"
              type="info"
              :closable="false"
              show-icon
              class="live-alert"
            />
          </div>
          <CameraPreview
            v-else
            :rotation="draft.preview_rotation"
            :live="status"
            :active="tab === 'live'"
            :enabled="draft.preview_enabled"
          />
          <div class="live-result-col">
            <div class="section-title">
              <div class="title-with-tip">
                <h2>本次{{ isQrMode ? "扫码" : "识别" }}结果</h2>
                <HelpTip
                  :content="
                    isHidScannerMode
                      ? '扫码枪输入后立即调用共享查询接口获取患者信息，核对无误后按设备 Enter 录入；再次扫码将直接覆盖本次结果。'
                      : isCameraQrMode
                        ? '绿色框为识别到的二维码 / 条形码。查到患者信息后按设备 Enter 录入；如需换人可点击「重新扫码」。'
                        : '青色为纸张边界，黄色为实际 OCR 区域，粉色为文字框。识别通过后按设备 Enter 录入，取走纸张将取消本次结果。'
                  "
                />
              </div>
              <el-button
                v-if="isQrMode || status.qr_code"
                size="small"
                :disabled="status.phase === 'entering'"
                @click="resetQrRound"
              >
                重新扫码
              </el-button>
            </div>

            <div v-if="isQrMode && status.qr_code" class="qr-code-line">
              <el-tag type="success" effect="plain">已扫码：{{ status.qr_code }}</el-tag>
            </div>

            <el-table :data="resultRows" size="small" border empty-text="暂无识别结果" class="live-result-table">
              <el-table-column prop="name" label="字段" min-width="110" />
              <el-table-column prop="value" label="值" min-width="150" />
              <el-table-column prop="score" label="置信度" width="82" align="center" />
            </el-table>

            <el-alert
              v-if="status.reason === 'entry_actions_not_configured'"
              title="当前模式尚未配置录入步骤，请前往「录入流程」配置。"
              type="warning"
              :closable="false"
              show-icon
              class="live-alert"
            />
            <el-alert
              v-else-if="status.reason === 'screen_mismatch'"
              title="当前设备屏幕与基准画面不匹配，请切回目标录入页面后重新按 Enter。"
              type="error"
              :closable="false"
              show-icon
              class="live-alert"
            />
          </div>
        </section>

        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>基础采集参数</h2>
              <HelpTip content="自动与手动模式都在获取信息后等待按 Enter 录入；开始填写后会继续完成本次录入，不受关闭识别开关中断。小屏主区域显示识别与录入状态，底部显示报告业务状态。" />
            </div>
          </div>
          <el-form label-position="top" :disabled="busy">
            <div class="settings-grid">
              <el-form-item v-if="!isHidScannerMode" label="触发方式">
                <el-select v-model="draft.mode">
                  <el-option :label="isCameraQrMode ? '自动：画面出现二维码自动查询' : '自动：纸张稳定后自动识别'" value="auto" />
                  <el-option :label="isCameraQrMode ? '手动：按 Enter 扫码并查询' : '手动：按 Enter 检测并识别'" value="manual" />
                </el-select>
              </el-form-item>
              <el-form-item v-else label="触发方式">
                <el-input model-value="扫码即查（扫码枪输入后立即查询）" disabled />
              </el-form-item>
              <el-form-item v-if="!isHidScannerMode" label="取走确认时间（秒）">
                <el-input-number v-model="draft.removal_seconds" :min="0.1" :max="5" :step="0.1" controls-position="right" />
              </el-form-item>
              <el-form-item v-if="!isHidScannerMode" label="预览旋转">
                <el-select v-model="draft.preview_rotation">
                  <el-option v-for="r in rotations" :key="r" :label="`${r}°`" :value="r" />
                </el-select>
              </el-form-item>
              <el-form-item label="小屏方向（顺时针）">
                <el-select v-model="draft.display_rotation">
                  <el-option label="横屏 270°（顺时针 90°）" :value="270" />
                  <el-option label="横屏 90°" :value="90" />
                  <el-option label="竖屏 0°" :value="0" />
                  <el-option label="竖屏 180°" :value="180" />
                </el-select>
              </el-form-item>
            </div>
          </el-form>
        </section>
      </el-tab-pane>

      <el-tab-pane v-if="!isQrMode && ocrProfile" label="OCR 识别字段" name="ocr_fields">
        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>纸张方案与识别区域</h2>
              <HelpTip content="仅用于摄像头 OCR 模式，与扫码查单字段完全隔离。左、上、右、下取值 0–1，表示拉正旋转后纸张上的相对识别区域。" />
            </div>
            <div class="inline-actions">
              <el-select v-model="draft.active_profile" size="small" :disabled="busy" style="width: 180px">
                <el-option v-for="p in draft.profiles" :key="p.id" :label="p.name" :value="p.id" />
              </el-select>
              <el-button size="small" :disabled="busy" @click="addProfile">新增方案</el-button>
              <el-button size="small" type="danger" plain :disabled="busy || draft.profiles.length === 1" @click="deleteProfile">
                删除方案
              </el-button>
            </div>
          </div>
          <el-form label-position="top" :disabled="busy">
            <div class="settings-grid">
              <el-form-item label="方案名称">
                <el-input v-model="ocrProfile.name" maxlength="80" />
              </el-form-item>
              <el-form-item label="OCR 旋转">
                <el-select v-model="ocrProfile.ocr_rotation">
                  <el-option v-for="r in rotations" :key="r" :label="`${r}°`" :value="r" />
                </el-select>
              </el-form-item>
              <el-form-item label="拉正纸张长边（像素）">
                <el-input-number v-model="ocrProfile.document_long_side" :min="256" :max="8192" :step="128" controls-position="right" />
              </el-form-item>
              <el-form-item v-for="(label, key) in regionLabels" :key="key" :label="`区域 · ${label}`">
                <el-input-number v-model="ocrProfile.region[key]" :min="0" :max="1" :step="0.01" :precision="2" controls-position="right" />
              </el-form-item>
            </div>
          </el-form>
        </section>

        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>OCR 提取字段</h2>
              <HelpTip content="展开行可调整置信度、最大取值距离、长度限制、正则与固定 ROI 区域。" />
            </div>
            <el-button size="small" type="primary" plain :disabled="busy" @click="addOcrField">+ 新增 OCR 字段</el-button>
          </div>
          <el-table :data="ocrProfile.fields" size="small" border class="field-table">
            <el-table-column label="启用" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.enabled" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="字段标识" min-width="135">
              <template #default="{ row }"><el-input v-model="row.field_key" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="显示名称" min-width="115">
              <template #default="{ row }"><el-input v-model="row.label" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="标签关键词" min-width="190">
              <template #default="{ row }">
                <el-select v-model="row.label_aliases" size="small" multiple filterable allow-create default-first-option :disabled="busy" />
              </template>
            </el-table-column>
            <el-table-column label="取值位置" width="138">
              <template #default="{ row }">
                <el-select v-model="row.position" size="small" :disabled="busy">
                  <el-option label="标签右侧" value="right" />
                  <el-option label="标签下方" value="below" />
                  <el-option label="先右侧后下方" value="right_then_below" />
                  <el-option label="指定相对区域" value="fixed_roi" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="字符类型" width="120">
              <template #default="{ row }">
                <el-select v-model="row.char_type" size="small" :disabled="busy">
                  <el-option v-for="(label, key) in charTypes" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="定长(0不限)" width="110">
              <template #default="{ row }">
                <el-input-number v-model="row.fixed_length" size="small" :disabled="busy" :min="0" :max="256" controls-position="right" style="width: 90px" />
              </template>
            </el-table-column>
            <el-table-column label="必填" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.required" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column type="expand" width="44">
              <template #default="{ row }">
                <div class="settings-grid field-details">
                  <el-form-item label="最低置信度">
                    <el-input-number v-model="row.min_ocr_score" size="small" :disabled="busy" :min="0" :max="1" :step="0.05" controls-position="right" />
                  </el-form-item>
                  <el-form-item label="最大取值距离">
                    <el-input-number v-model="row.max_distance" size="small" :disabled="busy" :min="0" :max="1" :step="0.01" controls-position="right" />
                  </el-form-item>
                  <el-form-item label="最短长度">
                    <el-input-number v-model="row.min_length" size="small" :disabled="busy" :min="0" :max="4096" controls-position="right" />
                  </el-form-item>
                  <el-form-item label="最长长度">
                    <el-input-number v-model="row.max_length" size="small" :disabled="busy" :min="1" :max="4096" controls-position="right" />
                  </el-form-item>
                  <el-form-item label="格式正则">
                    <el-input v-model="row.regex" size="small" :disabled="busy" placeholder="留空不限制" />
                  </el-form-item>
                  <el-form-item v-if="row.position === 'fixed_roi'" label="字段区域（左/上/右/下）">
                    <div class="coordinates">
                      <el-input-number
                        v-for="(_, i) in row.roi"
                        :key="i"
                        v-model="row.roi[i]"
                        size="small"
                        :disabled="busy"
                        :min="0"
                        :max="1"
                        :step="0.01"
                        controls-position="right"
                        style="width: 82px"
                      />
                    </div>
                  </el-form-item>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="64" align="center">
              <template #default="{ $index }">
                <el-button link size="small" type="danger" :disabled="busy" @click="ocrProfile.fields.splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>OCR 派生字段</h2>
              <HelpTip content="可从已启用的 OCR 字段派生出姓、名、出生年月日或大小写等，用于拆分录入。" />
            </div>
            <div class="inline-actions">
              <el-button size="small" :disabled="busy" @click="ensureNameSplitDerived">恢复姓/名拆分</el-button>
              <el-button size="small" :disabled="busy" @click="addDerivedField">+ 新增派生字段</el-button>
            </div>
          </div>
          <el-table :data="ocrProfile.derived_fields" size="small" border empty-text="未配置派生字段">
            <el-table-column label="启用" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.enabled" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="字段标识" min-width="140">
              <template #default="{ row }"><el-input v-model="row.field_key" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="显示名称" min-width="120">
              <template #default="{ row }"><el-input v-model="row.label" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="来源字段" min-width="140">
              <template #default="{ row, $index }">
                <el-select v-model="row.source" size="small" :disabled="busy">
                  <el-option v-for="f in derivedSources($index)" :key="f.field_key" :value="f.field_key" :label="f.label || f.field_key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="派生方法" width="130">
              <template #default="{ row }">
                <el-select v-model="row.operation" size="small" :disabled="busy">
                  <el-option v-for="(label, key) in derivedTypes" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="必填" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.required" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="操作" width="64" align="center">
              <template #default="{ $index }">
                <el-button link size="small" type="danger" :disabled="busy" @click="ocrProfile.derived_fields.splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>
      </el-tab-pane>

      <el-tab-pane v-if="isQrMode && qrProfile" label="扫码接口与字段" name="qr_fields">
        <section class="surface" v-if="draft.qr_api">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>扫码查询接口（摄像头扫码 / 扫码枪共用）</h2>
              <HelpTip content="摄像头轮询扫码与扫码枪直接扫码共用此查询接口、下方字段映射与录入流程，与摄像头 OCR 配置完全隔离。" />
            </div>
          </div>
          <el-form label-position="top" :disabled="busy" class="qr-basic-form">
            <div class="settings-grid qr-top-grid">
              <el-form-item label="查询接口地址">
                <el-input v-model="draft.qr_api.endpoint" placeholder="例如 http://192.168.43.118:39081/api/client/getMaster" />
              </el-form-item>
              <el-form-item label="查询依据">
                <el-radio-group v-model="draft.qr_api.param_name" size="small">
                  <el-radio-button value="patientId">患者 ID</el-radio-button>
                  <el-radio-button value="hisExamNo">检查单号</el-radio-button>
                  <el-radio-button value="reportNo">报告单号</el-radio-button>
                  <el-radio-button value="patientId,hisExamNo,reportNo">自动尝试</el-radio-button>
                </el-radio-group>
              </el-form-item>
            </div>
          </el-form>

          <el-collapse v-model="qrAdvancedOpen" class="qr-advanced-collapse">
            <el-collapse-item title="高级接口参数（请求方式、项目过滤、医院编码、正则与条形码）" name="advanced">
              <el-form label-position="top" :disabled="busy">
                <div class="settings-grid">
                  <el-form-item label="自定义查询参数名">
                    <el-input v-model="draft.qr_api.param_name" placeholder="多个用逗号分隔" />
                  </el-form-item>
                  <el-form-item label="请求方式">
                    <el-select v-model="draft.qr_api.method">
                      <el-option label="GET" value="GET" />
                      <el-option label="POST" value="POST" />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="医院编码 hospitalCode">
                    <el-input v-model="draft.qr_api.hospital_code" placeholder="留空沿用报告上传配置" />
                  </el-form-item>
                  <el-form-item label="检查项目参数名">
                    <el-select v-model="draft.qr_api.item_param_name" filterable allow-create default-first-option>
                      <el-option label="itemCodes" value="itemCodes" />
                      <el-option label="examItemCode" value="examItemCode" />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="检查项目编码">
                    <el-input v-model="draft.qr_api.item_codes" placeholder="留空不限制" />
                  </el-form-item>
                  <el-form-item label="请求超时（秒）">
                    <el-input-number v-model="draft.qr_api.timeout_seconds" :min="1" :max="30" :step="0.5" controls-position="right" />
                  </el-form-item>
                  <el-form-item label="URL 参数提取">
                    <el-input v-model="draft.qr_api.url_param" placeholder="如 cardno，留空自动" />
                  </el-form-item>
                  <el-form-item label="码值正则提取">
                    <el-input v-model="draft.qr_api.code_regex" placeholder="留空取全值" />
                  </el-form-item>
                  <el-form-item label="同时识别条形码">
                    <el-switch v-model="draft.qr_api.include_barcodes" />
                  </el-form-item>
                </div>
              </el-form>
            </el-collapse-item>
          </el-collapse>

          <div class="qr-test-bar">
            <el-select v-model="qrTestParamMode" size="small" class="qr-test-mode-select">
              <el-option label="按上方查询依据" value="" />
              <el-option label="按患者 ID（patientId）" value="patientId" />
              <el-option label="按检查单号（hisExamNo）" value="hisExamNo" />
              <el-option label="按报告单号（reportNo）" value="reportNo" />
            </el-select>
            <el-input
              v-model="qrTestCode"
              size="small"
              clearable
              class="qr-test-code-input"
              :placeholder="qrTestPlaceholder"
              @keyup.enter="runQrDirectTest"
            />
            <el-button size="small" type="primary" :loading="qrTesting" @click="runQrDirectTest">测试查询</el-button>
            <el-button v-if="isCameraQrMode" size="small" plain :loading="qrTesting" @click="runQrTest">画面扫码测试</el-button>
          </div>

          <div v-if="qrTestResult" class="qr-test-result">
            <div class="qr-test-head">
              <div class="qr-test-summary">
                <el-tag :type="qrTestResult.status === 'accepted' ? 'success' : qrTestResult.status === 'review_required' ? 'warning' : 'danger'" size="small">
                  {{ qrTestStatusText }}
                </el-tag>
                <span v-if="qrTestResult.matched_code">命中码值：<code>{{ qrTestResult.matched_code }}</code></span>
                <span v-if="qrTestResult.matched_param">参数：<code>{{ qrTestResult.matched_param }}</code></span>
                <span v-if="qrTestResult.timings?.query_ms != null" class="muted-text">{{ qrTestResult.timings.query_ms }} ms</span>
              </div>
              <el-button link size="small" @click="qrTestResult = null">收起</el-button>
            </div>
            <div v-if="qrTestResult.error" class="qr-test-error">{{ qrTestResult.error }}</div>
            <div v-if="qrTestRecordFields.length" class="qr-returned-section">
              <div class="qr-returned-toolbar">
                <span class="qr-sub-title">接口返回字段（{{ filteredQrRecordFields.length }}/{{ qrTestRecordFields.length }}）</span>
                <div class="qr-returned-filters">
                  <el-checkbox v-model="qrOnlyNonEmpty" size="small">仅显示有值</el-checkbox>
                  <el-input v-model="qrFieldFilter" size="small" clearable placeholder="搜索字段或值" style="width: 180px" />
                </div>
              </div>
              <el-table :data="filteredQrRecordFields" size="small" border max-height="260">
                <el-table-column label="接口字段" min-width="190">
                  <template #default="{ row }">
                    <span class="field-label-main">{{ suggestFieldLabel(row.path) }}</span>
                    <code class="field-path-sub">{{ row.path }}</code>
                  </template>
                </el-table-column>
                <el-table-column prop="value" label="返回值" min-width="150" show-overflow-tooltip />
                <el-table-column prop="pinyin_joined" label="转字母预览" min-width="130" show-overflow-tooltip />
                <el-table-column label="操作" width="160" align="center">
                  <template #default="{ row }">
                    <el-button link size="small" type="primary" :disabled="busy" @click="mapReturnedField(row)">加入字段</el-button>
                    <el-button link size="small" type="success" :disabled="busy" @click="addReturnedFieldToEntry(row, false)">
                      {{ isApiPathInActions(row.path) ? "再添录入" : "加入录入" }}
                    </el-button>
                  </template>
                </el-table-column>
              </el-table>
            </div>
          </div>
        </section>

        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>扫码字段映射</h2>
              <HelpTip content="定义扫码接口 JSON 路径与业务字段的对应关系，支持点号路径（如 patient.name）或 $qr_code（直接使用扫到的原始码值）。" />
            </div>
            <el-button size="small" type="primary" plain :disabled="busy" @click="addQrField">+ 新增扫码字段</el-button>
          </div>
          <el-table :data="qrProfile.fields" size="small" border>
            <el-table-column label="启用" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.enabled" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="字段标识" min-width="140">
              <template #default="{ row }"><el-input v-model="row.field_key" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="显示名称" min-width="120">
              <template #default="{ row }"><el-input v-model="row.label" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="接口字段路径（api_path）" min-width="190">
              <template #default="{ row }">
                <el-input v-model="row.api_path" size="small" :disabled="busy" placeholder="如 patientName / $qr_code" />
              </template>
            </el-table-column>
            <el-table-column label="必填" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.required" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="操作" width="64" align="center">
              <template #default="{ $index }">
                <el-button link size="small" type="danger" :disabled="busy" @click="qrProfile.fields.splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>扫码派生字段</h2>
              <HelpTip content="可从已启用的扫码字段派生出姓、名、出生年月日或大小写等，用于拆分录入。" />
            </div>
            <div class="inline-actions">
              <el-button size="small" :disabled="busy" @click="ensureNameSplitDerived">恢复姓/名拆分</el-button>
              <el-button size="small" :disabled="busy" @click="addDerivedField">+ 新增派生字段</el-button>
            </div>
          </div>
          <el-table :data="qrProfile.derived_fields" size="small" border empty-text="未配置派生字段">
            <el-table-column label="启用" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.enabled" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="字段标识" min-width="140">
              <template #default="{ row }"><el-input v-model="row.field_key" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="显示名称" min-width="120">
              <template #default="{ row }"><el-input v-model="row.label" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="来源字段" min-width="140">
              <template #default="{ row, $index }">
                <el-select v-model="row.source" size="small" :disabled="busy">
                  <el-option v-for="f in derivedSources($index)" :key="f.field_key" :value="f.field_key" :label="f.label || f.field_key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="派生方法" width="130">
              <template #default="{ row }">
                <el-select v-model="row.operation" size="small" :disabled="busy">
                  <el-option v-for="(label, key) in derivedTypes" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="必填" width="64" align="center">
              <template #default="{ row }"><el-switch v-model="row.required" size="small" :disabled="busy" /></template>
            </el-table-column>
            <el-table-column label="操作" width="64" align="center">
              <template #default="{ $index }">
                <el-button link size="small" type="danger" :disabled="busy" @click="qrProfile.derived_fields.splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>
      </el-tab-pane>

      <el-tab-pane v-if="activeModeProfile" label="录入流程" name="entry">
        <section class="surface screen-guard-bar" v-if="draft.screen_guard">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>设备屏幕校验（OCR / 扫码共用）</h2>
              <HelpTip content="通过 USB 采集卡在按 Enter 录入前校验设备画面。全屏模式校验多锚点相似度；窗口模式自动定位「主定位锚点」并按窗口拖动位移平移全部录入坐标。" />
            </div>
            <div class="inline-actions">
              <el-button size="small" type="primary" plain @click="openWorkbench('anchors')">打开屏幕工作台</el-button>
              <el-button size="small" type="primary" @click="openWorkbench('coords')">画面一键定位坐标</el-button>
              <el-button
                size="small"
                :loading="sgQuickTesting"
                :disabled="!draft.screen_guard.template_id || !draft.screen_guard.anchors.length"
                @click="quickTestScreenGuard"
              >
                快速测试匹配
              </el-button>
            </div>
          </div>

          <div class="sg-summary-row">
            <label class="ctrl-item">
              <span>录入前校验屏幕</span>
              <el-switch v-model="draft.screen_guard.enabled" :disabled="busy" />
            </label>
            <el-radio-group v-model="draft.screen_guard.mode" size="small" :disabled="busy">
              <el-radio-button value="fullscreen">全屏固定画面</el-radio-button>
              <el-radio-button value="window">可拖动窗口</el-radio-button>
            </el-radio-group>
            <el-tag :type="draft.screen_guard.template_id ? 'success' : 'info'" effect="plain" size="small">
              {{
                draft.screen_guard.template_id
                  ? `基准画面 ${draft.screen_guard.template_width}×${draft.screen_guard.template_height}`
                  : "未截取基准画面"
              }}
            </el-tag>
            <el-tag :type="draft.screen_guard.anchors.length ? 'success' : 'warning'" effect="plain" size="small">
              锚点 {{ draft.screen_guard.anchors.length }}/8
            </el-tag>
            <el-tag
              v-if="draft.screen_guard.mode === 'window'"
              :type="locatorAnchor ? 'primary' : 'warning'"
              effect="plain"
              size="small"
            >
              {{ locatorAnchor ? `主锚点：${locatorAnchor.label}` : "未设主定位锚点" }}
            </el-tag>
            <el-tag
              v-if="lastGuardSummary"
              :type="lastGuardSummary.matched ? 'success' : 'danger'"
              effect="light"
              size="small"
            >
              {{ lastGuardSummary.text }}
            </el-tag>
          </div>
        </section>

        <section class="surface">
          <div class="surface-heading">
            <div class="title-with-tip">
              <h2>{{ isQrMode ? "扫码录入动作（摄像头扫码 / 扫码枪共用）" : `OCR 录入动作 · ${activeModeProfile.name}` }}</h2>
              <HelpTip content="摄像头轮询扫码与扫码枪直接扫码共用同一套录入步骤，与 OCR 模式彼此独立。注意：「填写字段」本身已内置点击聚焦与 Ctrl+A 全选覆盖，无需在前面重复添加同坐标的「点击」步骤。未获取到的选填字段自动跳过；转字母仅改变录入文本，不改变识别结果。" />
            </div>
            <div class="inline-actions">
              <el-button size="small" :disabled="busy" @click="copyActionsFromOtherMode">
                {{ isQrMode ? "从 OCR 模式复制动作" : "从扫码模式复制动作" }}
              </el-button>
              <el-button size="small" type="primary" plain :disabled="busy" @click="addInputAction">+ 填写字段</el-button>
              <el-button size="small" :disabled="busy" @click="addGenderBranchAction">+ 性别分支</el-button>
              <el-button size="small" :disabled="busy" @click="addKeyAction">+ 按键</el-button>
            </div>
          </div>

          <div class="hid-inline-bar">
            <label class="hid-field">
              <span>目标屏幕宽</span>
              <el-input-number v-model="draft.hid.screen_width" size="small" :disabled="busy" :min="1" :max="16384" controls-position="right" style="width: 104px" />
            </label>
            <label class="hid-field">
              <span>目标屏幕高</span>
              <el-input-number v-model="draft.hid.screen_height" size="small" :disabled="busy" :min="1" :max="16384" controls-position="right" style="width: 104px" />
            </label>
            <label class="hid-field">
              <span>开始等待(ms)</span>
              <el-input-number v-model="draft.hid.start_delay_ms" size="small" :disabled="busy" :min="0" :max="10000" controls-position="right" style="width: 100px" />
            </label>
            <label class="hid-field">
              <span>默认间隔(ms)</span>
              <el-input-number v-model="draft.hid.action_delay_ms" size="small" :disabled="busy" :min="0" :max="10000" controls-position="right" style="width: 100px" />
            </label>
          </div>

          <el-table
            :data="activeModeProfile.actions"
            size="small"
            border
            empty-text="暂无录入步骤。请点击右上角添加步骤，或从另一模式复制。"
            class="entry-table"
          >
            <el-table-column type="index" label="#" width="42" align="center" />
            <el-table-column label="动作类型" width="112">
              <template #default="{ row }">
                <el-select v-model="row.type" size="small" :disabled="busy" @change="normalizeAction(row)">
                  <el-option v-for="(label, key) in actionTypes" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="字段 / 动作内容" min-width="185">
              <template #default="{ row }">
                <div v-if="row.type === 'input_field'" class="entry-field-cell">
                  <el-select v-model="row.field" size="small" :disabled="busy" style="width: 100%">
                    <el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" />
                  </el-select>
                  <span v-if="isQrMode && fieldApiSource(row.field)" class="field-source-hint">
                    来源：<code>{{ fieldApiSource(row.field) }}</code>
                  </span>
                  <span v-if="isQrMode && actionPreviewText(row)" class="entry-preview-val">
                    预览：{{ actionPreviewText(row) }}
                  </span>
                </div>
                <div v-else-if="row.type === 'gender_branch'" class="entry-field-cell">
                  <el-select v-model="row.field" size="small" :disabled="busy" style="width: 100%">
                    <el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" />
                  </el-select>
                  <span class="field-source-hint">
                    男 {{ (row.male_actions || []).length }} 步 / 女 {{ (row.female_actions || []).length }} 步
                  </span>
                </div>
                <KeyPicker
                  v-else-if="row.type === 'key' || row.type === 'hotkey'"
                  v-model="row.key"
                  v-model:modifiers="row.modifiers"
                  :hotkey="row.type === 'hotkey'"
                  :disabled="busy"
                />
                <div v-else-if="row.type === 'wait'" class="entry-inline">
                  <el-input-number v-model="row.milliseconds" size="small" :disabled="busy" :min="0" :max="60000" controls-position="right" style="width: 110px" />
                  <span class="muted-text">ms</span>
                </div>
                <div v-else-if="row.type === 'condition'" class="entry-inline">
                  <el-select v-model="row.field" size="small" :disabled="busy" style="width: 100px">
                    <el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" />
                  </el-select>
                  <el-input v-model="row.equals" size="small" :disabled="busy" placeholder="等于" style="width: 82px" />
                  <el-button size="small" :disabled="busy" @click="editCondition(row)">动作</el-button>
                </div>
                <span v-else class="muted-text">点击指定坐标</span>
              </template>
            </el-table-column>
            <el-table-column label="坐标 / 定位" min-width="260">
              <template #default="{ row }">
                <div v-if="['click', 'double_click', 'input_field'].includes(row.type)" class="entry-coord-wrap">
                  <div class="entry-coord-cell">
                    <el-input-number v-model="row.x" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_width - 1" controls-position="right" style="width: 88px" />
                    <el-input-number v-model="row.y" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_height - 1" controls-position="right" style="width: 88px" />
                    <el-button size="small" :disabled="busy" @click="openCoordinates(row)">鼠标定位</el-button>
                  </div>
                  <span v-if="draft.screen_guard?.mode === 'window' && locatorAnchor" class="coord-rel-hint">
                    相对主锚点 ΔX={{ formatSigned((row.x ?? 0) - locatorHidOrigin.x) }}, ΔY={{ formatSigned((row.y ?? 0) - locatorHidOrigin.y) }}
                  </span>
                </div>
                <div v-else-if="row.type === 'gender_branch'">
                  <el-button size="small" type="primary" plain :disabled="busy" @click="openGenderDialog(row)">
                    配置男 / 女点击流程
                  </el-button>
                </div>
                <span v-else class="muted-text">—</span>
              </template>
            </el-table-column>
            <el-table-column label="转字母 / 步后间隔" width="220">
              <template #default="{ row }">
                <div class="entry-opts-cell">
                  <div v-if="row.type === 'input_field'" class="entry-pinyin-cell">
                    <el-checkbox v-model="row.convert_to_pinyin" size="small" :disabled="busy">转字母</el-checkbox>
                    <el-select v-if="row.convert_to_pinyin" v-model="row.pinyin_spacing" size="small" :disabled="busy" style="width: 96px">
                      <el-option label="连写" value="joined" />
                      <el-option label="加空格" value="syllables" />
                    </el-select>
                  </div>
                  <el-input-number
                    v-model="row.delay_after_ms"
                    size="small"
                    :disabled="busy"
                    :min="0"
                    :max="60000"
                    controls-position="right"
                    style="width: 86px"
                    title="步后间隔(ms)"
                  />
                </div>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="116" align="center">
              <template #default="{ $index }">
                <el-button link size="small" :disabled="busy || $index === 0" @click="moveAction($index, -1)">上移</el-button>
                <el-button link size="small" :disabled="busy || $index === activeModeProfile.actions.length - 1" @click="moveAction($index, 1)">下移</el-button>
                <el-button link size="small" type="danger" :disabled="busy" @click="activeModeProfile.actions.splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>
      </el-tab-pane>

      <el-tab-pane label="识别历史" name="history">
        <section class="surface">
          <div class="surface-heading">
            <h2>识别历史</h2>
            <el-button size="small" @click="loadHistory">刷新</el-button>
          </div>
          <el-table :data="history" size="small" border>
            <el-table-column label="时间" width="175">
              <template #default="{ row }">{{ new Date(row.created * 1000).toLocaleString() }}</template>
            </el-table-column>
            <el-table-column prop="profile" label="配置" width="120" />
            <el-table-column prop="state" label="状态" width="115" />
            <el-table-column label="字段值" min-width="220">
              <template #default="{ row }">
                <div v-for="(item, key) in row.fields" :key="key">{{ fieldLabelMap[key] || key }}：{{ item.value }}</div>
              </template>
            </el-table-column>
            <el-table-column prop="error" label="错误" min-width="150" />
            <el-table-column label="耗时(ms)" width="96" align="right">
              <template #default="{ row }">{{ row.timings?.total_ms || row.timings?.entry_ms || "—" }}</template>
            </el-table-column>
          </el-table>
          <div class="history-pages">
            <el-button size="small" :disabled="historyOffset === 0" @click="historyOffset = Math.max(0, historyOffset - 50); loadHistory()">上一页</el-button>
            <el-button size="small" :disabled="history.length < 50" @click="historyOffset += 50; loadHistory()">下一页</el-button>
          </div>
        </section>
      </el-tab-pane>
    </el-tabs>

    <CoordinatePicker
      v-if="coordinateTarget"
      :width="draft.hid.screen_width"
      :height="draft.hid.screen_height"
      :initial-x="coordinateTarget.x ?? 0"
      :initial-y="coordinateTarget.y ?? 0"
      :disabled="busy"
      @cancel="coordinateTarget = null"
      @confirm="applyCoordinates"
    />

    <ScreenWorkbench
      v-if="workbenchVisible && draft && activeModeProfile"
      :screen-guard="draft.screen_guard"
      :actions="activeModeProfile.actions"
      :field-label-map="fieldLabelMap"
      :hid="draft.hid"
      :initial-mode="workbenchMode"
      :disabled="busy"
      @close="workbenchVisible = false"
    />

    <el-dialog v-model="genderDialog" title="性别分支点击流程" width="min(860px, 94vw)" :close-on-click-modal="false">
      <div v-if="genderTarget" class="gender-dialog-body">
        <div v-for="branch in genderBranches" :key="branch.key" class="gender-branch-box">
          <div class="gender-branch-head">
            <div class="title-with-tip">
              <strong>{{ branch.title }}</strong>
              <HelpTip :content="branch.hint" />
            </div>
            <div class="gender-branch-btns">
              <el-button size="small" :disabled="busy" @click="addGenderStep(branch.key, 'click')">+ 点击</el-button>
              <el-button size="small" :disabled="busy" @click="addGenderStep(branch.key, 'key')">+ 按键</el-button>
              <el-button size="small" :disabled="busy" @click="addGenderStep(branch.key, 'wait')">+ 等待</el-button>
              <el-button v-if="branch.key === 'male_actions'" size="small" plain type="primary" :disabled="busy" @click="applyDropdownPreset(branch.key)">下拉 2 步模板</el-button>
              <el-button v-else size="small" plain :disabled="busy || !(genderTarget.male_actions || []).length" @click="copyMaleToFemale">复用男流程结构</el-button>
            </div>
          </div>
          <el-table :data="genderTarget[branch.key]" size="small" border empty-text="暂未设置步骤（命中该性别时不操作）">
            <el-table-column type="index" label="#" width="42" align="center" />
            <el-table-column label="步骤类型" width="110">
              <template #default="{ row }">
                <el-select v-model="row.type" size="small" :disabled="busy" @change="normalizeAction(row)">
                  <el-option v-for="(label, key) in genderStepTypes" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="坐标 / 按键 / 等待" min-width="280">
              <template #default="{ row }">
                <div v-if="['click', 'double_click'].includes(row.type)" class="entry-coord-cell">
                  <el-input-number v-model="row.x" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_width - 1" controls-position="right" style="width: 92px" />
                  <el-input-number v-model="row.y" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_height - 1" controls-position="right" style="width: 92px" />
                  <el-button size="small" :disabled="busy" @click="openCoordinates(row)">鼠标定位</el-button>
                </div>
                <KeyPicker
                  v-else-if="row.type === 'key' || row.type === 'hotkey'"
                  v-model="row.key"
                  v-model:modifiers="row.modifiers"
                  :hotkey="row.type === 'hotkey'"
                  :disabled="busy"
                />
                <div v-else-if="row.type === 'wait'" class="entry-inline">
                  <el-input-number v-model="row.milliseconds" size="small" :disabled="busy" :min="0" :max="60000" controls-position="right" style="width: 110px" />
                  <span class="muted-text">ms</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="步后间隔(ms)" width="118">
              <template #default="{ row }">
                <el-input-number v-model="row.delay_after_ms" size="small" :disabled="busy" :min="0" :max="60000" controls-position="right" style="width: 92px" />
              </template>
            </el-table-column>
            <el-table-column label="操作" width="116" align="center">
              <template #default="{ $index }">
                <el-button link size="small" :disabled="busy || $index === 0" @click="moveGenderStep(branch.key, $index, -1)">上移</el-button>
                <el-button link size="small" :disabled="busy || $index === genderTarget[branch.key].length - 1" @click="moveGenderStep(branch.key, $index, 1)">下移</el-button>
                <el-button link size="small" type="danger" :disabled="busy" @click="genderTarget[branch.key].splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>
      <template #footer>
        <el-button plain @click="genderDialog = false; openWorkbench('coords')">去采集画面定位</el-button>
        <el-button type="primary" @click="genderDialog = false">完成</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="conditionDialog" title="条件内动作" width="min(600px, 92vw)">
      <el-input v-model="conditionJson" type="textarea" :rows="10" />
      <template #footer>
        <el-button @click="conditionDialog = false">取消</el-button>
        <el-button type="primary" @click="saveCondition">保存动作</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { api, errorMessage } from "@/api/client";
import CameraPreview from "@/components/CameraPreview.vue";
import CoordinatePicker from "@/components/CoordinatePicker.vue";
import HelpTip from "@/components/HelpTip.vue";
import KeyPicker from "@/components/KeyPicker.vue";
import ScreenWorkbench from "@/components/ScreenWorkbench.vue";

const draft = ref(null);
const status = ref({});
const history = ref([]);
const loading = ref(false);
const saving = ref(false);
const tab = ref("live");
const historyOffset = ref(0);

const conditionDialog = ref(false);
const conditionJson = ref("");
let conditionTarget = null;
let timer = null;
let tick = 0;

const coordinateTarget = ref(null);
const workbenchVisible = ref(false);
const workbenchMode = ref("anchors");
const sgQuickTesting = ref(false);
const sgLastQuickResult = ref(null);

const genderDialog = ref(false);
const genderTarget = ref(null);
const qrTesting = ref(false);
const qrTestResult = ref(null);
const qrTestCode = ref("");
const qrTestParamMode = ref("");
const qrFieldFilter = ref("");
const qrOnlyNonEmpty = ref(true);
const qrAdvancedOpen = ref([]);
const hidScannerDevices = ref([]);
const hidScannerLoading = ref(false);

const rotations = [0, 90, 180, 270];
const regionLabels = { left: "左", top: "上", right: "右", bottom: "下" };
const phaseNames = {
  starting: "正在启动",
  waiting_paper: "等待放纸",
  paper_moving: "纸张移动中",
  recognizing: "识别中",
  waiting_entry: "等待录入",
  entering: "录入中",
  complete: "完成",
  exception: "异常",
  disabled: "识别已关闭"
};
const charTypes = { any: "不限", digits: "数字", alnum: "字母和数字", chinese: "中文" };
const derivedTypes = { copy: "复制", surname: "姓", given_name: "名", year: "出生年", month: "出生月", day: "出生日", uppercase: "大写", lowercase: "小写" };
const actionTypes = { input_field: "填写字段", gender_branch: "性别分支", click: "点击", double_click: "双击", key: "按键", hotkey: "组合键", wait: "等待", condition: "条件动作" };
const genderStepTypes = { click: "点击", double_click: "双击", key: "按键", hotkey: "组合键", wait: "等待" };
const genderBranches = [
  { key: "male_actions", title: "如果为「男」执行", hint: "自动匹配：男 / 男性 / M / Male / 1" },
  { key: "female_actions", title: "如果为「女」执行", hint: "自动匹配：女 / 女性 / F / Female / 2" }
];
const reasons = {
  camera_unavailable: "摄像头暂未就绪",
  waiting_stability: "等待纸张稳定",
  press_enter_to_recognize: "按 Enter 开始识别",
  usb_disconnected: "请连接电脑 USB",
  hid_disabled: "请启用带 HID 的 USB 模式",
  usb_busy: "USB 正在处理报告，请稍后按 Enter",
  field_validation_failed: "字段校验未通过，请检查识别或查询结果",
  configuration_changed: "配置已切换，请重新触发识别",
  hid_KeyboardFeedbackError: "键盘状态反馈未通过，本次填写已停止",
  entry_actions_not_configured: "请先配置填写动作",
  paper_removed: "申请单已取走",
  qr_not_found: "画面中未识别到二维码",
  qr_decoder_unavailable: "二维码解码库不可用",
  qr_api_not_configured: "未配置扫码查询接口地址",
  qr_api_failed: "扫码接口查询失败，请检查网络或配置",
  qr_patient_not_found: "接口未查到对应患者信息",
  hid_scanner_disconnected: "未检测到 USB HID 扫码枪，请检查连接",
  hid_scanner_code_invalid: "扫码枪内容未匹配码值提取规则",
  source_mode_changed: "信息获取方式已切换",
  qr_reset: "已重置，请重新扫码",
  screen_mismatch: "当前设备屏幕与基准画面不匹配",
  screen_capture_unavailable: "USB 采集卡未就绪或无信号",
  screen_template_missing: "尚未截取基准画面",
  screen_target_out_of_bounds: "窗口偏移后录入坐标超出屏幕边界",
  screen_guard_not_configured: "屏幕门禁未配置校验锚点"
};

const defaultQrApi = () => ({
  endpoint: "",
  method: "GET",
  param_name: "patientId",
  item_param_name: "itemCodes",
  item_codes: "",
  hospital_code: "",
  timeout_seconds: 5,
  include_barcodes: false,
  url_param: "",
  code_regex: "",
  field_mapping: {}
});

const defaultQrProfile = () => ({
  id: "qr",
  name: "扫码查单",
  fields: [
    { field_key: "patient_name", label: "姓名", api_path: "patientName", enabled: true, required: true },
    { field_key: "patient_id", label: "患者 ID", api_path: "patientId", enabled: true, required: true },
    { field_key: "sex", label: "性别", api_path: "sex", enabled: true, required: false }
  ],
  derived_fields: [
    { field_key: "patient_surname", label: "姓", source: "patient_name", operation: "surname", enabled: true, required: false },
    { field_key: "patient_given_name", label: "名", source: "patient_name", operation: "given_name", enabled: true, required: false }
  ],
  actions: []
});

const defaultScreenGuard = () => ({
  enabled: false,
  device: "auto",
  mode: "fullscreen",
  match_threshold: 0.82,
  search_margin_px: 20,
  window_verify_margin_px: 8,
  capture_width: 1920,
  capture_height: 1080,
  template_id: "",
  template_width: 1920,
  template_height: 1080,
  template_updated_at: 0,
  anchors: []
});

const defaultHidScanner = () => ({
  device: "auto"
});

const API_FIELD_LABELS = {
  patientName: "姓名", patientId: "患者 ID", sex: "性别", gender: "性别", age: "年龄",
  ageUnit: "年龄单位", birthday: "出生日期", birthDate: "出生日期", phone: "电话", mobile: "电话",
  idCard: "身份证号", hisExamNo: "申请单号", reportNo: "报告号", orderNo: "医嘱号",
  examItemName: "检查项目", examItemNames: "检查项目", examItemCode: "检查项目编码",
  examPartName: "检查部位", examParts: "检查部位", reqDeptName: "申请科室", reqDocName: "申请医生",
  executionDeptName: "执行科室", clinicalDiagnosisName: "临床诊断", clinicalSymptoms: "临床症状",
  patientSource: "患者来源", inpatientNo: "住院号", outpatientNo: "门诊号", visitCardNo: "就诊卡号",
  ward: "病区", bedNo: "床号", height: "身高", weight: "体重", visitId: "就诊次数",
  accnum: "检查号", deviceName: "设备名称", deviceAe: "设备编码", examState: "检查状态",
  patientNamePinyinSearch: "姓名拼音"
};

const DEFAULT_ALIAS_BY_API_PATH = {
  patientname: "patient_name", name: "patient_name", patient_name: "patient_name",
  patientid: "patient_id", patient_id: "patient_id", cardno: "patient_id",
  sex: "sex", gender: "sex", age: "age", birthday: "birthday", phone: "phone",
  idcard: "id_card", hisexamno: "his_exam_no", reportno: "report_no",
  inpatientno: "inpatient_no", outpatientno: "outpatient_no", visitcardno: "visit_card_no",
  ward: "ward", bedno: "bed_no", examitemname: "exam_item_name", examitemcode: "exam_item_code",
  reqdeptname: "req_dept_name", reqdocname: "req_doc_name", clinicaldiagnosisname: "clinical_diagnosis",
  patientsource: "patient_source", visitid: "visit_id", height: "height", weight: "weight"
};

const DEFAULT_API_PATH_BY_KEY = {
  patient_name: "patientName",
  patient_id: "patientId",
  sex: "sex",
  age: "age",
  birthday: "birthday",
  phone: "phone",
  id_card: "idCard",
  his_exam_no: "hisExamNo",
  report_no: "reportNo"
};

const busy = computed(() => ["recognizing", "waiting_entry", "entering"].includes(status.value.phase));
const isCameraQrMode = computed(() => (draft.value?.source_mode || "ocr") === "qr_api");
const isHidScannerMode = computed(() => (draft.value?.source_mode || "ocr") === "hid_scanner");
const isQrMode = computed(() => isCameraQrMode.value || isHidScannerMode.value);
const ocrProfile = computed(() => draft.value?.profiles?.find((p) => p.id === draft.value.active_profile) || null);
const qrProfile = computed(() => draft.value?.qr_profile || null);
const activeModeProfile = computed(() => (isQrMode.value ? qrProfile.value : ocrProfile.value));

const hidScannerTagType = computed(() => {
  const conn = status.value?.hid_scanner?.connection;
  if (conn === "connected") return "success";
  if (conn === "disconnected") return "warning";
  return "info";
});

const hidScannerStatusText = computed(() => {
  const conn = status.value?.hid_scanner?.connection;
  if (conn === "connected") return "已连接";
  if (conn === "disconnected") return "未连接";
  if (conn === "idle") return "待机";
  return "未启动";
});

const allFields = computed(() =>
  [...(activeModeProfile.value?.fields || []), ...(activeModeProfile.value?.derived_fields || [])].filter((f) => f.enabled !== false)
);

const phaseLabel = computed(() => {
  const phase = status.value.phase;
  const sm = status.value.source_mode || draft.value?.source_mode || "ocr";
  if (sm === "hid_scanner") {
    if (phase === "waiting_paper") {
      return status.value?.hid_scanner?.connection === "disconnected" ? "扫码枪未连接" : "等待扫码枪扫码";
    }
    if (phase === "recognizing") return "扫码查询中";
    if (phase === "complete") return "录入完成，可继续扫码";
  } else if (sm === "qr_api") {
    if (phase === "waiting_paper") return "等待扫码";
    if (phase === "recognizing") return "扫码查询中";
  }
  return phaseNames[phase] || "正在启动";
});

const reasonText = computed(() => {
  if (status.value.reason === "press_enter_to_recognize" && (status.value.source_mode || draft.value?.source_mode) === "qr_api") {
    return "按 Enter 开始扫码";
  }
  return reasons[status.value.reason] || status.value.reason || "";
});

const fieldLabelMap = computed(() => {
  const map = { ...(status.value.field_labels || {}) };
  for (const prof of [...(draft.value?.profiles || []), draft.value?.qr_profile].filter(Boolean)) {
    for (const item of [...(prof.fields || []), ...(prof.derived_fields || [])]) {
      if (item?.field_key) map[item.field_key] = item.label || item.field_key;
    }
  }
  for (const item of [...(activeModeProfile.value?.fields || []), ...(activeModeProfile.value?.derived_fields || [])]) {
    if (item?.field_key) map[item.field_key] = item.label || item.field_key;
  }
  return map;
});

const resultRows = computed(() =>
  Object.entries(status.value.fields || {}).map(([key, item]) => ({
    name: fieldLabelMap.value[key] || key,
    value: item.value,
    score: `${Math.round((item.probability || 0) * 100)}%`
  }))
);

const locatorAnchor = computed(() => {
  const list = draft.value?.screen_guard?.anchors || [];
  return list.find((a) => a.role === "locator") || list[0] || null;
});

const locatorHidOrigin = computed(() => {
  const a = locatorAnchor.value;
  if (!a || !draft.value?.hid) return { x: 0, y: 0 };
  const tw = draft.value.screen_guard.template_width || 1920;
  const th = draft.value.screen_guard.template_height || 1080;
  return {
    x: Math.round((a.x * draft.value.hid.screen_width) / Math.max(1, tw)),
    y: Math.round((a.y * draft.value.hid.screen_height) / Math.max(1, th))
  };
});

const lastGuardSummary = computed(() => {
  const res = sgLastQuickResult.value || status.value?.screen_guard;
  if (!res || typeof res.matched !== "boolean") return null;
  const ms = res.elapsed_ms != null ? ` · ${res.elapsed_ms}ms` : "";
  if (res.matched) {
    const dx = res.offset?.dx || 0;
    const dy = res.offset?.dy || 0;
    const shift = dx || dy ? ` (Δ${formatSigned(dx)},${formatSigned(dy)})` : "";
    return { matched: true, text: `最近匹配通过${shift}${ms}` };
  }
  return { matched: false, text: `最近未匹配${ms}` };
});

const qrTestStatusText = computed(() => {
  const map = { accepted: "查询成功", no_code: "未识别到二维码", not_found: "未查到患者信息", review_required: "必填字段缺失", error: "查询失败" };
  return map[qrTestResult.value?.status] || qrTestResult.value?.status || "";
});

const qrTestPlaceholder = computed(() => {
  const mode = qrTestParamMode.value || draft.value?.qr_api?.param_name || "patientId";
  if (mode === "hisExamNo") return "输入检查单号（hisExamNo）";
  if (mode === "reportNo") return "输入报告单号（reportNo）";
  if (mode.includes(",")) return "输入患者 ID 或检查单号";
  return `输入患者 ID（${mode}），如 60019825336`;
});

const qrTestRecordFields = computed(() => qrTestResult.value?.record_fields || []);
const filteredQrRecordFields = computed(() => {
  const kw = qrFieldFilter.value.trim().toLowerCase();
  return qrTestRecordFields.value.filter((item) => {
    if (qrOnlyNonEmpty.value && !String(item.value || "").trim()) return false;
    if (!kw) return true;
    return item.path.toLowerCase().includes(kw) || String(item.value || "").toLowerCase().includes(kw);
  });
});

function formatSigned(val) {
  const n = Number(val) || 0;
  return n >= 0 ? `+${n}` : String(n);
}

function suggestFieldKey(apiPath) {
  const cleaned = String(apiPath || "").trim();
  const direct = DEFAULT_ALIAS_BY_API_PATH[cleaned.toLowerCase()];
  if (direct) return direct;
  let snake = cleaned
    .replace(/\./g, "_")
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .replace(/[^A-Za-z0-9_]+/g, "_")
    .replace(/_+/g, "_")
    .replace(/^_+|_+$/g, "")
    .toLowerCase();
  if (!snake || !/^[a-z]/.test(snake)) snake = "api_" + (snake || "field");
  return snake.slice(0, 64);
}

function suggestFieldLabel(apiPath) {
  const leaf = String(apiPath || "").split(".").pop() || apiPath;
  return API_FIELD_LABELS[apiPath] || API_FIELD_LABELS[leaf] || leaf;
}

function mappedQrFieldForApiPath(apiPath) {
  if (!qrProfile.value) return null;
  for (const field of qrProfile.value.fields) {
    if (field.enabled === false) continue;
    if (field.api_path === apiPath) return field;
  }
  const expectedKey = DEFAULT_ALIAS_BY_API_PATH[String(apiPath || "").toLowerCase()];
  if (expectedKey) {
    const found = qrProfile.value.fields.find((f) => f.enabled !== false && f.field_key === expectedKey && !f.api_path);
    if (found) return found;
  }
  const snake = suggestFieldKey(apiPath);
  return qrProfile.value.fields.find((f) => f.enabled !== false && f.field_key === snake && !f.api_path) || null;
}

function ensureQrFieldForApiPath(apiPath) {
  if (!qrProfile.value) return null;
  const existing = mappedQrFieldForApiPath(apiPath);
  if (existing) {
    existing.api_path = apiPath;
    return existing;
  }
  let fieldKey = suggestFieldKey(apiPath);
  const usedKeys = new Set([
    ...qrProfile.value.fields.map((f) => f.field_key),
    ...qrProfile.value.derived_fields.map((f) => f.field_key)
  ]);
  const baseKey = fieldKey;
  let suffix = 2;
  while (usedKeys.has(fieldKey)) {
    fieldKey = `${baseKey.slice(0, 58)}_${suffix++}`;
  }
  const created = {
    field_key: fieldKey,
    label: suggestFieldLabel(apiPath),
    api_path: apiPath,
    enabled: true,
    required: false
  };
  qrProfile.value.fields.push(created);
  return created;
}

function mapReturnedField(row) {
  const field = ensureQrFieldForApiPath(row.path);
  if (!field) return;
  ElMessage.success(`已将 ${row.path} 加入扫码字段「${field.label}」`);
}

function isGenderField(name) {
  const key = String(name || "").split(".").pop().toLowerCase();
  return ["sex", "gender", "patientsex", "patient_sex"].includes(key);
}

function createGenderBranchAction(fieldKey) {
  const delay = draft.value?.hid?.action_delay_ms ?? 150;
  return {
    type: "gender_branch",
    field: fieldKey,
    male_actions: [{ type: "click", x: 0, y: 0, delay_after_ms: delay }],
    female_actions: [{ type: "click", x: 0, y: 0, delay_after_ms: delay }],
    delay_after_ms: 0
  };
}

function addActionForFieldKey(fieldKey, convertToPinyin = false) {
  if (!activeModeProfile.value) return;
  activeModeProfile.value.actions.push({
    type: "input_field",
    field: fieldKey,
    x: 0,
    y: 0,
    convert_to_pinyin: Boolean(convertToPinyin),
    pinyin_spacing: "joined",
    delay_after_ms: draft.value?.hid?.action_delay_ms ?? 150
  });
}

function addReturnedFieldToEntry(row, convertToPinyin = false) {
  const field = ensureQrFieldForApiPath(row.path);
  if (!field || !qrProfile.value) return;
  if (isGenderField(row.path) || isGenderField(field.field_key)) {
    const branchAction = createGenderBranchAction(field.field_key);
    qrProfile.value.actions.push(branchAction);
    openGenderDialog(branchAction);
    ElMessage.success(`已为「${field.label}」创建性别分支，请定位男 / 女点击步骤`);
    return;
  }
  qrProfile.value.actions.push({
    type: "input_field",
    field: field.field_key,
    x: 0,
    y: 0,
    convert_to_pinyin: Boolean(convertToPinyin),
    pinyin_spacing: "joined",
    delay_after_ms: draft.value?.hid?.action_delay_ms ?? 150
  });
  ElMessage.success(`已将「${field.label}」加入扫码录入流程`);
}

function isApiPathInActions(apiPath) {
  if (!qrProfile.value) return false;
  const mapped = mappedQrFieldForApiPath(apiPath);
  if (!mapped) return false;
  return qrProfile.value.actions.some((a) => ["input_field", "gender_branch"].includes(a.type) && a.field === mapped.field_key);
}

function fieldApiSource(fieldKey) {
  if (!fieldKey || !qrProfile.value) return "";
  const base = qrProfile.value.fields.find((f) => f.field_key === fieldKey);
  if (base?.api_path) return base.api_path;
  const derived = qrProfile.value.derived_fields.find((d) => d.field_key === fieldKey);
  if (derived) return `派生自 ${fieldLabelMap.value[derived.source] || derived.source}`;
  return "";
}

function normalizeGenderValue(raw) {
  const text = String(raw || "").trim().toLowerCase();
  if (["男", "男性", "m", "male", "1"].includes(text)) return "male";
  if (["女", "女性", "f", "female", "2"].includes(text)) return "female";
  return "";
}

function actionPreviewText(action) {
  if (!action || !["input_field", "gender_branch"].includes(action.type) || !action.field || !qrTestResult.value) return "";
  const previews = qrTestResult.value.field_previews || {};
  let info = previews[action.field];
  if (!info) {
    const field = qrProfile.value?.fields?.find((f) => f.field_key === action.field);
    const mappedPath = field?.api_path || "";
    if (mappedPath === "$qr_code") {
      const v = String(qrTestResult.value.matched_code || "");
      if (v) info = { value: v, pinyin_joined: v, pinyin_syllables: v };
    } else if (mappedPath) {
      const found = qrTestRecordFields.value.find((item) => item.path === mappedPath);
      if (found) info = found;
    }
  }
  if (!info || !info.value) return "";
  if (action.type === "gender_branch") {
    const g = normalizeGenderValue(info.value);
    if (g === "male") return `${info.value} → 男流程（${(action.male_actions || []).length} 步）`;
    if (g === "female") return `${info.value} → 女流程（${(action.female_actions || []).length} 步）`;
    return `${info.value} → 未命中`;
  }
  if (action.convert_to_pinyin) {
    return action.pinyin_spacing === "syllables" ? info.pinyin_syllables : info.pinyin_joined;
  }
  return info.value;
}

function normalizeDraft(config) {
  config.preview_enabled = config.preview_enabled !== false;
  config.source_mode = ["ocr", "qr_api", "hid_scanner"].includes(config.source_mode) ? config.source_mode : "ocr";
  config.qr_api = { ...defaultQrApi(), ...(config.qr_api || {}), field_mapping: { ...((config.qr_api && config.qr_api.field_mapping) || {}) } };
  config.qr_profile = config.qr_profile
    ? {
        ...defaultQrProfile(),
        ...config.qr_profile,
        fields: Array.isArray(config.qr_profile.fields) ? config.qr_profile.fields : defaultQrProfile().fields,
        derived_fields: Array.isArray(config.qr_profile.derived_fields) ? config.qr_profile.derived_fields : [],
        actions: Array.isArray(config.qr_profile.actions) ? config.qr_profile.actions : []
      }
    : defaultQrProfile();
  config.screen_guard = {
    ...defaultScreenGuard(),
    ...(config.screen_guard || {}),
    anchors: Array.isArray(config.screen_guard?.anchors) ? config.screen_guard.anchors : []
  };
  config.hid_scanner = {
    ...defaultHidScanner(),
    ...(config.hid_scanner || {})
  };
  config.profiles.forEach((p) =>
    p.fields.forEach((f) => {
      f.roi ||= [0, 0, 1, 1];
      f.regex ||= "";
      f.max_distance ??= 0.25;
      f.min_length ??= 0;
      f.max_length ??= 4096;
    })
  );
  return config;
}

async function load() {
  loading.value = true;
  try {
    const [c, s] = await Promise.all([api.get("/api/recognition/config"), api.get("/api/recognition/status")]);
    draft.value = normalizeDraft(c.data.config);
    status.value = s.data;
    syncTabToMode();
    await Promise.all([loadHistory(), loadHidScanners()]);
  } catch (e) {
    ElMessage.error(errorMessage(e));
  } finally {
    loading.value = false;
  }
}

function syncTabToMode() {
  if (isQrMode.value && tab.value === "ocr_fields") tab.value = "qr_fields";
  if (!isQrMode.value && tab.value === "qr_fields") tab.value = "ocr_fields";
}

async function save() {
  saving.value = true;
  try {
    const r = await api.put("/api/recognition/config", draft.value);
    draft.value = normalizeDraft(r.data.config);
    ElMessage.success("配置已保存");
  } catch (e) {
    ElMessage.error(errorMessage(e));
  } finally {
    saving.value = false;
  }
}

async function saveReportSwitch() {
  try {
    const r = await api.get("/api/recognition/config");
    r.data.config.report_enabled = draft.value.report_enabled;
    await api.put("/api/recognition/config", r.data.config);
    ElMessage.success("报告上传开关已更新");
  } catch (e) {
    draft.value.report_enabled = !draft.value.report_enabled;
    ElMessage.error(errorMessage(e));
  }
}

async function saveRecognitionSwitch() {
  try {
    const r = await api.get("/api/recognition/config");
    r.data.config.enabled = draft.value.enabled;
    await api.put("/api/recognition/config", r.data.config);
    ElMessage.success(draft.value.enabled ? "识别录入已启用" : "识别录入已关闭");
  } catch (e) {
    draft.value.enabled = !draft.value.enabled;
    ElMessage.error(errorMessage(e));
  }
}

async function savePreviewSwitch() {
  try {
    const r = await api.get("/api/recognition/config");
    r.data.config.preview_enabled = draft.value.preview_enabled;
    await api.put("/api/recognition/config", r.data.config);
    ElMessage.success(draft.value.preview_enabled ? "摄像头预览已开启" : "摄像头预览已关闭");
  } catch (e) {
    draft.value.preview_enabled = !draft.value.preview_enabled;
    ElMessage.error(errorMessage(e));
  }
}

const SOURCE_MODE_LABELS = {
  ocr: "摄像头 OCR",
  qr_api: "摄像头轮询扫码",
  hid_scanner: "扫码枪直接扫码"
};

async function saveSourceMode(nextMode) {
  const previous = draft.value.source_mode;
  draft.value.source_mode = nextMode;
  syncTabToMode();
  try {
    const r = await api.get("/api/recognition/config");
    r.data.config.source_mode = nextMode;
    await api.put("/api/recognition/config", r.data.config);
    if (nextMode === "hid_scanner") {
      loadHidScanners();
    }
    ElMessage.success(`已切换为：${SOURCE_MODE_LABELS[nextMode] || nextMode}`);
  } catch (e) {
    draft.value.source_mode = previous;
    syncTabToMode();
    ElMessage.error(errorMessage(e));
  }
}

async function loadHidScanners() {
  hidScannerLoading.value = true;
  try {
    const { data } = await api.get("/api/recognition/hid-scanner/devices");
    hidScannerDevices.value = Array.isArray(data.devices) ? data.devices : [];
  } catch {
    // ignore when endpoint is unavailable
  } finally {
    hidScannerLoading.value = false;
  }
}

async function saveHidScannerDevice(nextDevice) {
  const previous = draft.value.hid_scanner?.device || "auto";
  draft.value.hid_scanner = { ...(draft.value.hid_scanner || defaultHidScanner()), device: nextDevice || "auto" };
  try {
    const r = await api.get("/api/recognition/config");
    r.data.config.hid_scanner = { ...(r.data.config.hid_scanner || defaultHidScanner()), device: nextDevice || "auto" };
    await api.put("/api/recognition/config", r.data.config);
    ElMessage.success("扫码枪设备已更新");
  } catch (e) {
    draft.value.hid_scanner.device = previous;
    ElMessage.error(errorMessage(e));
  }
}

async function runQrTest() {
  qrTesting.value = true;
  try {
    const r = await api.post("/api/recognition/qr-test", { config: draft.value });
    qrTestResult.value = r.data;
  } catch (e) {
    ElMessage.error(errorMessage(e));
  } finally {
    qrTesting.value = false;
  }
}

async function runQrDirectTest() {
  const code = qrTestCode.value.trim();
  if (!code) {
    ElMessage.warning("请先输入测试用的患者 ID 或检查单号");
    return;
  }
  qrTesting.value = true;
  try {
    const payload = { config: draft.value, code };
    if (qrTestParamMode.value) payload.param_name = qrTestParamMode.value;
    const r = await api.post("/api/recognition/qr-test", payload);
    qrTestResult.value = r.data;
  } catch (e) {
    ElMessage.error(errorMessage(e));
  } finally {
    qrTesting.value = false;
  }
}

async function resetQrRound() {
  try {
    const r = await api.post("/api/recognition/qr-reset");
    status.value = r.data;
    ElMessage.success("已重置扫码状态");
  } catch (e) {
    ElMessage.error(errorMessage(e));
  }
}

async function loadHistory() {
  try {
    history.value = (await api.get("/api/recognition/history", { params: { limit: 50, offset: historyOffset.value } })).data.items;
  } catch (e) {
    ElMessage.error(errorMessage(e));
  }
}

function addProfile() {
  const p = JSON.parse(JSON.stringify(ocrProfile.value));
  p.id = "profile_" + Date.now();
  p.name = "新配置";
  draft.value.profiles.push(p);
  draft.value.active_profile = p.id;
}

async function deleteProfile() {
  try {
    await ElMessageBox.confirm("删除当前 OCR 方案？", "删除方案", { type: "warning" });
    draft.value.profiles = draft.value.profiles.filter((p) => p.id !== ocrProfile.value.id);
    draft.value.active_profile = draft.value.profiles[0].id;
  } catch {
    // cancelled
  }
}

function addOcrField() {
  ocrProfile.value.fields.push({
    field_key: "field_" + Date.now(),
    label: "新字段",
    label_aliases: [],
    enabled: true,
    required: false,
    position: "right_then_below",
    char_type: "any",
    fixed_length: 0,
    min_ocr_score: 0.65,
    max_distance: 0.25,
    min_length: 0,
    max_length: 4096,
    regex: "",
    roi: [0, 0, 1, 1]
  });
}

function addQrField() {
  qrProfile.value.fields.push({
    field_key: "qr_field_" + Date.now(),
    label: "新字段",
    api_path: "",
    enabled: true,
    required: false
  });
}

function addDerivedField() {
  const target = activeModeProfile.value;
  if (!target) return;
  target.derived_fields.push({
    field_key: "derived_" + Date.now(),
    label: "派生字段",
    source: target.fields[0]?.field_key || "",
    operation: "copy",
    enabled: true,
    required: false
  });
}

function ensureNameSplitDerived() {
  const target = activeModeProfile.value;
  if (!target) return;
  const nameField = target.fields.find((f) => f.field_key === "patient_name" && f.enabled !== false) || target.fields.find((f) => f.enabled !== false);
  if (!nameField) return;
  const presets = [
    { field_key: "patient_surname", label: "姓", source: nameField.field_key, operation: "surname", enabled: true, required: false },
    { field_key: "patient_given_name", label: "名", source: nameField.field_key, operation: "given_name", enabled: true, required: false }
  ];
  let added = 0;
  for (const preset of presets) {
    if (!target.derived_fields.some((item) => item.field_key === preset.field_key || (item.source === preset.source && item.operation === preset.operation))) {
      target.derived_fields.push(preset);
      added += 1;
    }
  }
  ElMessage.success(added ? "已恢复「姓」「名」两个派生字段，记得保存配置" : "「姓」「名」字段已存在");
}

function derivedSources(index) {
  const target = activeModeProfile.value;
  if (!target) return [];
  return [...target.fields, ...target.derived_fields.slice(0, index)].filter((f) => f.enabled !== false);
}

function normalizeAction(a) {
  a.x ||= 0;
  a.y ||= 0;
  a.key ||= "tab";
  a.modifiers ||= [];
  a.milliseconds ||= 0;
  a.field ||= allFields.value[0]?.field_key || "";
  a.equals ||= "";
  a.action ||= { type: "key", key: "tab" };
  if (a.type === "gender_branch") {
    a.male_actions ||= [{ type: "click", x: 0, y: 0, delay_after_ms: 150 }];
    a.female_actions ||= [{ type: "click", x: 0, y: 0, delay_after_ms: 150 }];
    a.delay_after_ms ??= 0;
  }
}

function addInputAction() {
  const first = allFields.value[0]?.field_key || activeModeProfile.value?.fields?.[0]?.field_key || "";
  addActionForFieldKey(first, false);
}

function addKeyAction() {
  activeModeProfile.value?.actions.push({
    type: "key",
    key: "tab",
    delay_after_ms: draft.value?.hid?.action_delay_ms ?? 150
  });
}

function addGenderBranchAction() {
  const target = activeModeProfile.value;
  if (!target) return;
  let field = target.fields.find((f) => f.enabled !== false && isGenderField(f.field_key));
  if (!field && isQrMode.value) {
    field = ensureQrFieldForApiPath("sex");
  }
  const branchAction = createGenderBranchAction(field?.field_key || allFields.value[0]?.field_key || "");
  target.actions.push(branchAction);
  openGenderDialog(branchAction);
}

function moveAction(i, d) {
  const a = activeModeProfile.value.actions;
  [a[i], a[i + d]] = [a[i + d], a[i]];
}

async function copyActionsFromOtherMode() {
  const src = isQrMode.value ? ocrProfile.value : qrProfile.value;
  const dst = activeModeProfile.value;
  if (!src || !dst) return;
  if (!src.actions?.length) {
    ElMessage.warning(isQrMode.value ? "OCR 模式当前没有录入动作可复制" : "扫码模式当前没有录入动作可复制");
    return;
  }
  if (dst.actions.length) {
    try {
      await ElMessageBox.confirm(
        `将用${isQrMode.value ? " OCR " : "扫码"}模式的 ${src.actions.length} 条录入动作覆盖当前列表，是否继续？`,
        "复制录入动作",
        { type: "warning" }
      );
    } catch {
      return;
    }
  }
  const cloned = JSON.parse(JSON.stringify(src.actions));
  const existingKeys = new Set([...dst.fields, ...dst.derived_fields].filter((f) => f.enabled !== false).map((f) => f.field_key));
  const srcFieldMap = new Map([...(src.fields || []), ...(src.derived_fields || [])].map((f) => [f.field_key, f]));
  const srcDerivedMap = new Map((src.derived_fields || []).map((f) => [f.field_key, f]));
  let addedFields = 0;

  function ensureKeyInTarget(key) {
    if (!key || existingKeys.has(key)) return;
    const derivedSpec = srcDerivedMap.get(key);
    if (derivedSpec) {
      ensureKeyInTarget(derivedSpec.source);
      dst.derived_fields.push({ ...JSON.parse(JSON.stringify(derivedSpec)), enabled: true, required: false });
      existingKeys.add(key);
      addedFields += 1;
      return;
    }
    const srcField = srcFieldMap.get(key);
    const label = srcField?.label || key;
    if (isQrMode.value) {
      dst.fields.push({
        field_key: key,
        label,
        api_path: DEFAULT_API_PATH_BY_KEY[key] || "",
        enabled: true,
        required: false
      });
    } else {
      dst.fields.push({
        field_key: key,
        label,
        label_aliases: [label],
        enabled: true,
        required: false,
        position: "right_then_below",
        char_type: "any",
        fixed_length: 0,
        min_ocr_score: 0.65,
        max_distance: 0.25,
        min_length: 0,
        max_length: 4096,
        regex: "",
        roi: [0, 0, 1, 1]
      });
    }
    existingKeys.add(key);
    addedFields += 1;
  }

  for (const act of cloned) {
    if (["input_field", "gender_branch", "condition"].includes(act.type) && act.field) {
      ensureKeyInTarget(act.field);
    }
    if (act.type === "condition" && act.action?.field) {
      ensureKeyInTarget(act.action.field);
    }
  }
  dst.actions = cloned;
  ElMessage.success(
    addedFields
      ? `已复制 ${cloned.length} 条动作，并自动补齐 ${addedFields} 个缺失字段，请记得保存配置`
      : `已复制 ${cloned.length} 条录入动作，请记得保存配置`
  );
}

function openWorkbench(mode) {
  workbenchMode.value = mode === "coords" ? "coords" : "anchors";
  workbenchVisible.value = true;
}

async function quickTestScreenGuard() {
  sgQuickTesting.value = true;
  try {
    const { data } = await api.post("/api/recognition/screen-guard/test", draft.value.screen_guard);
    sgLastQuickResult.value = data;
    if (data.matched) {
      const dx = data.offset?.dx || 0;
      const dy = data.offset?.dy || 0;
      const offsetTxt = dx || dy ? `，窗口偏移 (${formatSigned(dx)}, ${formatSigned(dy)})` : "";
      ElMessage.success(`屏幕匹配通过（${data.elapsed_ms} ms${offsetTxt}）`);
    } else {
      ElMessage.warning(reasons[data.reason] || data.error || "当前设备画面与基准画面不匹配");
    }
  } catch (e) {
    ElMessage.error(errorMessage(e, "测试匹配失败"));
  } finally {
    sgQuickTesting.value = false;
  }
}

function openCoordinates(action) {
  const { screen_width, screen_height } = draft.value.hid;
  if (![screen_width, screen_height].every((value) => Number.isInteger(value) && value >= 1 && value <= 16384)) {
    ElMessage.warning("请先填写有效的目标屏幕宽高");
    return;
  }
  coordinateTarget.value = action;
}

function applyCoordinates(point) {
  if (!coordinateTarget.value || busy.value) return;
  Object.assign(coordinateTarget.value, point);
  coordinateTarget.value = null;
  ElMessage.success("坐标已回填，保存配置后生效");
}

function openGenderDialog(action) {
  normalizeAction(action);
  genderTarget.value = action;
  genderDialog.value = true;
}

function addGenderStep(branchKey, stepType) {
  if (!genderTarget.value) return;
  const delay = draft.value?.hid?.action_delay_ms ?? 150;
  genderTarget.value[branchKey].push({
    type: stepType,
    x: 0,
    y: 0,
    key: "down",
    modifiers: [],
    milliseconds: 200,
    delay_after_ms: delay
  });
}

function moveGenderStep(branchKey, index, delta) {
  const list = genderTarget.value?.[branchKey];
  if (!list) return;
  [list[index], list[index + delta]] = [list[index + delta], list[index]];
}

function applyDropdownPreset(branchKey) {
  if (!genderTarget.value) return;
  const delay = draft.value?.hid?.action_delay_ms ?? 150;
  genderTarget.value[branchKey] = [
    { type: "click", x: 0, y: 0, delay_after_ms: delay },
    { type: "click", x: 0, y: 0, delay_after_ms: delay }
  ];
}

function copyMaleToFemale() {
  if (!genderTarget.value) return;
  genderTarget.value.female_actions = JSON.parse(JSON.stringify(genderTarget.value.male_actions || []));
  ElMessage.success("已复制男流程结构，请修改女选项的坐标或按键");
}

function editCondition(a) {
  normalizeAction(a);
  conditionTarget = a;
  conditionJson.value = JSON.stringify(a.action, null, 2);
  conditionDialog.value = true;
}

function saveCondition() {
  try {
    const action = JSON.parse(conditionJson.value);
    if (!action || typeof action !== "object" || !action.type) throw Error("动作格式无效");
    conditionTarget.action = action;
    conditionDialog.value = false;
  } catch (e) {
    ElMessage.error(e.message);
  }
}

onMounted(async () => {
  await load();
  timer = setInterval(async () => {
    try {
      status.value = (await api.get("/api/recognition/status")).data;
      if (++tick % 20 === 0 && tab.value === "history") await loadHistory();
    } catch {
      // ignore polling error
    }
  }, 500);
});

onUnmounted(() => clearInterval(timer));
</script>

<style scoped>
.business-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 14px 20px;
}

.controls-left,
.controls-right,
.inline-actions,
.section-title,
.history-pages {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.section-title {
  justify-content: space-between;
  margin-bottom: 10px;
}

.section-title h2 {
  margin: 0;
  font-size: 16px;
}

.ctrl-item {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13.5px;
  color: #35465a;
}

.ctrl-divider {
  width: 1px;
  height: 20px;
  background: #dfe5ec;
}

.reason-text {
  font-size: 13px;
  color: #5b6d80;
}

.live-grid {
  display: grid;
  grid-template-columns: minmax(280px, 1.15fr) minmax(280px, 1fr);
  gap: 20px;
}

.live-result-col {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.live-result-table {
  width: 100%;
}

.live-alert {
  margin-top: 12px;
}

.hid-scanner-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid #e4eaf0;
  border-radius: 6px;
  background: #fafcfe;
  min-width: 0;
}

.hid-scanner-device-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.hid-scanner-label {
  font-size: 13px;
  color: #35465a;
  white-space: nowrap;
}

.hid-scanner-select {
  flex: 1;
  min-width: 220px;
}

.hid-scanner-meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
}

.hid-meta-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid #e8eef4;
  border-radius: 5px;
  background: #fff;
  font-size: 13px;
  word-break: break-all;
}

.settings-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 14px 18px;
}

.qr-top-grid {
  grid-template-columns: minmax(280px, 1.4fr) minmax(260px, 1fr);
}

.field-table,
.entry-table {
  width: 100%;
}

.field-details {
  padding: 14px 18px;
  background: #f8fafc;
}

.coordinates {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.qr-code-line {
  margin: 0 0 10px;
}

.qr-advanced-collapse {
  margin: 4px 0 12px;
  border-top: none;
}

.qr-test-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding-top: 12px;
  border-top: 1px solid #ebeef5;
}

.qr-test-mode-select {
  width: 195px;
}

.qr-test-code-input {
  flex: 1;
  min-width: 200px;
  max-width: 340px;
}

.qr-test-result {
  margin-top: 12px;
  padding: 12px 14px;
  border: 1px solid #e4eaf0;
  border-radius: 6px;
  background: #fafcfe;
}

.qr-test-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.qr-test-summary {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13px;
}

.qr-test-error {
  margin-top: 6px;
  font-size: 13px;
  color: #c45656;
}

.qr-returned-section {
  margin-top: 10px;
}

.qr-returned-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.qr-sub-title {
  font-size: 13px;
  font-weight: 600;
  color: #2c3e50;
}

.qr-returned-filters {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.field-label-main {
  font-weight: 500;
  margin-right: 6px;
}

.field-path-sub {
  font-size: 12px;
  color: #7b8a97;
}

.sg-summary-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.hid-inline-bar {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  padding: 10px 14px;
  margin-bottom: 14px;
  border: 1px solid #e4eaf0;
  border-radius: 5px;
  background: #f8fafc;
}

.hid-field {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: #475569;
}

.entry-field-cell,
.entry-coord-wrap {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-source-hint {
  font-size: 11.5px;
  color: #7b8a97;
}

.coord-rel-hint {
  font-size: 11.5px;
  color: #0798dd;
  font-variant-numeric: tabular-nums;
}

.entry-inline,
.entry-coord-cell,
.entry-pinyin-cell,
.entry-opts-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.entry-preview-val {
  font-size: 12px;
  color: #16a34a;
}

.muted-text {
  color: #7b8a97;
  font-size: 12.5px;
}

.history-pages {
  justify-content: flex-end;
  margin-top: 14px;
}

.gender-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.gender-branch-box {
  padding: 12px 14px;
  border: 1px solid #e4eaf0;
  border-radius: 6px;
  background: #fafcfe;
}

.gender-branch-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.gender-branch-btns {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

@media (max-width: 900px) {
  .live-grid,
  .qr-top-grid {
    grid-template-columns: 1fr;
  }
  .qr-test-mode-select,
  .qr-test-code-input {
    width: 100%;
    max-width: none;
  }
}
</style>
