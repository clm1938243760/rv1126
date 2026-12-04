<template>
  <div class="page-shell" v-loading="loading">
    <div class="page-heading"><h1>识别录入</h1><div class="page-actions">
      <el-button @click="load">刷新</el-button><el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
    </div></div>
    <section class="surface business-controls" v-if="draft">
      <label>报告上传 <el-switch v-model="draft.report_enabled" @change="saveReportSwitch" /></label>
      <label>识别录入 <el-switch v-model="draft.enabled" @change="saveRecognitionSwitch" /></label>
      <label>摄像头预览 <el-switch v-model="draft.preview_enabled" @change="savePreviewSwitch" /></label>
      <label>信息获取方式
        <el-radio-group :model-value="draft.source_mode" size="small" :disabled="status.phase === 'entering'" @change="saveSourceMode">
          <el-radio-button value="ocr">摄像头 OCR</el-radio-button>
          <el-radio-button value="qr_api">扫码 + 接口查询</el-radio-button>
        </el-radio-group>
      </label>
      <el-tag :type="status.phase === 'exception' ? 'danger' : 'success'">{{ phaseLabel }}</el-tag>
      <span>{{ reasonText }}</span>
    </section>
    <el-tabs v-if="draft" v-model="tab">
      <el-tab-pane label="画面与流程" name="live">
        <section class="surface live-grid">
          <CameraPreview :rotation="draft.preview_rotation" :live="status" :active="tab === 'live'" :enabled="draft.preview_enabled" />
          <div>
            <div class="section-title">
              <h2>本次识别结果</h2>
              <el-button v-if="isQrMode || status.qr_code" size="small" :disabled="status.phase === 'entering'" @click="resetQrRound">重新扫码</el-button>
            </div>
            <p v-if="isQrMode && status.qr_code" class="qr-code-line">
              <el-tag type="success" effect="plain">已扫码：{{ status.qr_code }}</el-tag>
            </p>
            <p>{{ isQrMode ? '扫码并查到患者信息后，按设备上的 Enter 开始填写。' : '识别通过后，按设备上的 Enter 开始填写。' }}</p>
            <p>{{ isQrMode ? '绿色为识别到的二维码 / 条形码边框。' : '青色为实时纸张边界；黄色为本次实际 OCR 区域；粉色为本次 OCR 文字框。' }}</p>
            <el-table :data="resultRows" empty-text="暂无识别结果"><el-table-column prop="name" label="字段" />
              <el-table-column prop="value" label="识别值" /><el-table-column prop="score" label="置信度" width="100" /></el-table>
            <p v-if="status.phase === 'waiting_entry'">{{ isQrMode ? '等待 Enter 确认；如需更换患者可点击“重新扫码”。' : '等待 Enter 确认；取走申请单后取消本次结果。' }}</p>
            <p v-if="status.reason === 'entry_actions_not_configured'">请先配置填写位置和录入动作。</p>
          </div>
        </section>
        <el-form label-position="top" :disabled="busy" class="surface">
          <div class="settings-grid">
            <el-form-item label="触发方式"><el-select v-model="draft.mode"><el-option :label="isQrMode ? '自动：画面出现二维码后自动查询' : '自动：纸张稳定后识别'" value="auto" /><el-option :label="isQrMode ? '手动：按 Enter 扫码并查询' : '手动：按 Enter 检测纸张并识别'" value="manual" /></el-select></el-form-item>
            <el-form-item label="取走确认时间（秒）"><el-input-number v-model="draft.removal_seconds" :min="0.1" :max="5" :step="0.1" /></el-form-item>
            <el-form-item label="预览旋转"><el-select v-model="draft.preview_rotation"><el-option v-for="r in rotations" :key="r" :label="`${r}°`" :value="r" /></el-select></el-form-item>
            <el-form-item label="小屏方向（顺时针）"><el-select v-model="draft.display_rotation"><el-option label="横屏 270°（原方向顺时针 90°）" :value="270" /><el-option label="横屏 90°" :value="90" /><el-option label="竖屏 0°" :value="0" /><el-option label="竖屏 180°" :value="180" /></el-select></el-form-item>
          </div>
          <p>自动和手动模式都在获取到信息后等待按 Enter 录入。填写开始后，会继续完成本次填写。</p>
          <p>小屏采用黑底白字和彩色状态，主区域显示识别与录入步骤，底部显示报告业务状态；识别开关关闭时，已开始的填写仍会完成。</p>
        </el-form>
        <section v-if="isQrMode && draft.qr_api" class="surface qr-shortcut-bar">
          <div class="section-title">
            <div class="qr-shortcut-info">
              <strong>扫码查询接口：</strong>
              <code>{{ draft.qr_api.endpoint || '自动沿用报告上传服务 /api/client/getMaster' }}</code>
              <span>查询依据：<code>{{ qrParamModeLabel }}</code></span>
            </div>
            <el-button type="primary" plain size="small" @click="tab = 'qr'">配置接口与录入字段</el-button>
          </div>
        </section>
      </el-tab-pane>
      <el-tab-pane label="扫码查询" name="qr">
        <section v-if="draft.qr_api" class="surface qr-config-section">
          <div class="section-title">
            <h2>查询接口与测试</h2>
            <el-tag :type="isQrMode ? 'success' : 'info'" effect="plain">{{ isQrMode ? '当前已启用扫码模式' : '当前为 OCR 模式（可先调试保存）' }}</el-tag>
          </div>
          <el-form label-position="top" :disabled="busy" class="qr-basic-form">
            <el-form-item label="查询接口地址">
              <el-input v-model="draft.qr_api.endpoint" clearable placeholder="留空自动沿用报告上传服务的 /api/client/getMaster" />
            </el-form-item>
            <el-form-item label="查询依据（扫码时按以下参数查接口）">
              <el-radio-group v-model="draft.qr_api.param_name">
                <el-radio-button value="patientId">患者 ID（patientId）</el-radio-button>
                <el-radio-button value="hisExamNo">检查单号（hisExamNo）</el-radio-button>
                <el-radio-button value="reportNo">报告单号（reportNo）</el-radio-button>
                <el-radio-button value="patientId,hisExamNo,reportNo">自动（患者 ID / 检查单号）</el-radio-button>
              </el-radio-group>
            </el-form-item>
          </el-form>
          <el-collapse v-model="qrAdvancedOpen" class="qr-advanced-collapse">
            <el-collapse-item title="高级接口选项（请求方式、检查项目过滤、医院编码、正则与条形码）" name="advanced">
              <el-form label-position="top" :disabled="busy">
                <div class="settings-grid">
                  <el-form-item label="自定义查询参数名">
                    <el-input v-model="draft.qr_api.param_name" placeholder="多个用逗号分隔，如 patientId,hisExamNo,reportNo" />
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
                  <el-form-item label="检查项目编码（可选）">
                    <el-input v-model="draft.qr_api.item_codes" placeholder="留空不限制项目" />
                  </el-form-item>
                  <el-form-item label="请求超时（秒）">
                    <el-input-number v-model="draft.qr_api.timeout_seconds" :min="1" :max="30" :step="0.5" />
                  </el-form-item>
                  <el-form-item label="URL 参数提取">
                    <el-input v-model="draft.qr_api.url_param" placeholder="如 cardno，留空自动识别" />
                  </el-form-item>
                  <el-form-item label="码值正则提取">
                    <el-input v-model="draft.qr_api.code_regex" placeholder="如 ([0-9]{8,})，留空取全值" />
                  </el-form-item>
                  <el-form-item label="同时识别条形码">
                    <el-switch v-model="draft.qr_api.include_barcodes" />
                  </el-form-item>
                </div>
              </el-form>
            </el-collapse-item>
          </el-collapse>
          <div class="qr-test-bar">
            <el-select v-model="qrTestParamMode" class="qr-test-mode-select">
              <el-option label="按上方查询依据" value="" />
              <el-option label="按患者 ID（patientId）" value="patientId" />
              <el-option label="按检查单号（hisExamNo）" value="hisExamNo" />
              <el-option label="按报告单号（reportNo）" value="reportNo" />
            </el-select>
            <el-input
              v-model="qrTestCode"
              clearable
              class="qr-test-code-input"
              :placeholder="qrTestPlaceholder"
              @keyup.enter="runQrDirectTest"
            />
            <el-button type="primary" :loading="qrTesting" @click="runQrDirectTest">测试查询</el-button>
            <el-button plain :loading="qrTesting" @click="runQrTest">画面扫码测试</el-button>
          </div>
          <div v-if="qrTestResult" class="qr-test-result">
            <div class="qr-test-head">
              <div class="qr-test-summary">
                <el-tag :type="qrTestResult.status === 'accepted' ? 'success' : (qrTestResult.status === 'review_required' ? 'warning' : 'danger')" size="small">
                  {{ qrTestStatusText }}
                </el-tag>
                <span v-if="qrTestResult.meta?.param_name">
                  <code>{{ qrTestResult.meta.param_name }}={{ qrTestResult.matched_code }}</code>
                </span>
                <span v-else-if="qrTestResult.matched_code"><code>{{ qrTestResult.matched_code }}</code></span>
                <span v-if="qrTestResult.meta?.http_status" class="muted-text">HTTP {{ qrTestResult.meta.http_status }}</span>
                <span v-if="qrTestResult.timings?.total_ms !== undefined" class="muted-text">{{ qrTestResult.timings.total_ms }} ms</span>
              </div>
              <el-button link size="small" @click="qrTestResult = null">收起</el-button>
            </div>
            <p v-if="qrTestResult.meta?.url" class="qr-test-meta">{{ qrTestResult.meta.url }}</p>
            <p v-if="qrTestResult.error" class="qr-test-error">{{ qrTestResult.error }}</p>
            <div v-if="qrTestRecordFields.length" class="qr-returned-section">
              <div class="qr-returned-toolbar">
                <span class="qr-sub-title">返回字段（{{ filteredQrRecordFields.length }}/{{ qrTestRecordFields.length }}）</span>
                <div class="qr-returned-filters">
                  <el-input v-model="qrFieldFilter" clearable size="small" placeholder="筛选字段或值" style="width:180px" />
                  <el-checkbox v-model="qrOnlyNonEmpty">仅看非空</el-checkbox>
                </div>
              </div>
              <el-table :data="filteredQrRecordFields" size="small" max-height="280" border class="field-table">
                <el-table-column label="接口字段" min-width="180">
                  <template #default="{ row }">
                    <span class="field-label-main">{{ suggestFieldLabel(row.path) }}</span>
                    <code class="field-path-sub">{{ row.path }}</code>
                  </template>
                </el-table-column>
                <el-table-column label="返回值" min-width="200">
                  <template #default="{ row }">
                    <span>{{ row.value || '（空）' }}</span>
                    <span v-if="row.has_chinese" class="pinyin-hint">{{ row.pinyin_joined }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="126" align="center">
                  <template #default="{ row }">
                    <el-button
                      size="small"
                      :type="isApiPathInActions(row.path) ? 'success' : 'primary'"
                      plain
                      :disabled="busy"
                      @click="addReturnedFieldToEntry(row, false)"
                    >
                      {{ isApiPathInActions(row.path) ? '再添一条' : '加入录入' }}
                    </el-button>
                  </template>
                </el-table-column>
              </el-table>
            </div>
          </div>
        </section>
        <section v-if="draft.qr_api && profile" class="surface">
          <div class="section-title qr-entry-top">
            <h2>录入信息 · {{ profile.name }}</h2>
            <div class="qr-entry-toolbar">
              <div class="qr-screen-inline">
                <span>目标屏幕</span>
                <el-input-number v-model="draft.hid.screen_width" size="small" :disabled="busy" :min="1" :max="16384" controls-position="right" style="width:96px" />
                <span>×</span>
                <el-input-number v-model="draft.hid.screen_height" size="small" :disabled="busy" :min="1" :max="16384" controls-position="right" style="width:96px" />
              </div>
              <el-button size="small" :disabled="busy" @click="ensureNameSplitDerived">姓/名拆分</el-button>
              <el-button size="small" type="primary" plain :disabled="busy" @click="addQrInputAction">新增字段录入</el-button>
              <el-button size="small" :disabled="busy" @click="addGenderBranchAction">新增性别分支</el-button>
              <el-button size="small" :disabled="busy" @click="profile.actions.push({ type: 'key', key: 'tab', delay_after_ms: 150 })">新增按键</el-button>
            </div>
          </div>
          <el-table :data="profile.actions" size="small" border empty-text="暂无录入项。请在上方测试查询后点击「加入录入」，或点击右上角新增。" class="qr-entry-table">
            <el-table-column type="index" label="#" width="44" align="center" />
            <el-table-column label="动作" width="112">
              <template #default="{ row }">
                <el-select v-model="row.type" size="small" :disabled="busy" @change="normalizeAction(row)">
                  <el-option v-for="(label, key) in actionTypes" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="录入内容" min-width="190">
              <template #default="{ row }">
                <div v-if="row.type === 'input_field'" class="entry-field-cell">
                  <el-select v-model="row.field" size="small" :disabled="busy" style="width:100%">
                    <el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" />
                  </el-select>
                  <span v-if="fieldApiSource(row.field)" class="field-source-hint">接口：<code>{{ fieldApiSource(row.field) }}</code></span>
                </div>
                <div v-else-if="row.type === 'gender_branch'" class="entry-field-cell">
                  <el-select v-model="row.field" size="small" :disabled="busy" style="width:100%">
                    <el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" />
                  </el-select>
                  <span class="field-source-hint">男 {{ (row.male_actions || []).length }} 步 / 女 {{ (row.female_actions || []).length }} 步</span>
                </div>
                <div v-else-if="row.type === 'key' || row.type === 'hotkey'" class="entry-inline">
                  <el-input v-model="row.key" size="small" :disabled="busy" placeholder="如 tab / enter" />
                  <el-select v-if="row.type === 'hotkey'" v-model="row.modifiers" multiple size="small" :disabled="busy" placeholder="修饰键">
                    <el-option v-for="m in ['ctrl','shift','alt','win']" :key="m" :value="m" :label="m" />
                  </el-select>
                </div>
                <el-input-number v-else-if="row.type === 'wait'" v-model="row.milliseconds" size="small" :disabled="busy" :min="0" :max="60000" controls-position="right" style="width:110px" />
                <div v-else-if="row.type === 'condition'" class="entry-inline">
                  <el-select v-model="row.field" size="small" :disabled="busy" style="width:100px">
                    <el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" />
                  </el-select>
                  <el-input v-model="row.equals" size="small" :disabled="busy" placeholder="等于" style="width:76px" />
                  <el-button size="small" link type="primary" :disabled="busy" @click="editCondition(row)">动作</el-button>
                </div>
                <span v-else class="muted-text">—</span>
              </template>
            </el-table-column>
            <el-table-column label="屏幕坐标 (X / Y)" width="248">
              <template #default="{ row }">
                <div v-if="['click','double_click','input_field'].includes(row.type)" class="entry-coord-cell">
                  <el-input-number v-model="row.x" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_width - 1" controls-position="right" style="width:82px" />
                  <el-input-number v-model="row.y" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_height - 1" controls-position="right" style="width:82px" />
                  <el-button size="small" :disabled="busy" @click="openCoordinates(row)">定位</el-button>
                </div>
                <el-button v-else-if="row.type === 'gender_branch'" size="small" type="primary" plain :disabled="busy" @click="openGenderDialog(row)">
                  设置男 / 女点击流程
                </el-button>
                <span v-else class="muted-text">—</span>
              </template>
            </el-table-column>
            <el-table-column label="转字母" width="176">
              <template #default="{ row }">
                <div v-if="row.type === 'input_field'" class="entry-pinyin-cell">
                  <el-switch :model-value="row.convert_to_pinyin ?? false" size="small" :disabled="busy" @update:model-value="row.convert_to_pinyin = $event" />
                  <el-select
                    v-if="row.convert_to_pinyin"
                    size="small"
                    :model-value="row.pinyin_spacing ?? 'joined'"
                    :disabled="busy"
                    style="width:108px"
                    @update:model-value="row.pinyin_spacing = $event"
                  >
                    <el-option label="连写 zhangsan" value="joined" />
                    <el-option label="空格 zhang san" value="syllables" />
                  </el-select>
                </div>
                <span v-else class="muted-text">—</span>
              </template>
            </el-table-column>
            <el-table-column label="录入预览" min-width="120">
              <template #default="{ row }">
                <code v-if="actionPreviewText(row)" class="entry-preview-val">{{ actionPreviewText(row) }}</code>
                <span v-else class="muted-text">—</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="122" align="center">
              <template #default="{ $index }">
                <el-button link size="small" :disabled="busy || $index === 0" @click="moveAction($index, -1)">上移</el-button>
                <el-button link size="small" :disabled="busy || $index === profile.actions.length - 1" @click="moveAction($index, 1)">下移</el-button>
                <el-button link size="small" type="danger" :disabled="busy" @click="profile.actions.splice($index, 1)">删</el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>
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
        <section class="surface"><h2>填写动作 · {{ profile.name }}</h2><p>按列表顺序执行。字段值来自本次 OCR 或扫码接口查询，未获取到的选填字段会跳过。只配置填写和页面定位，不添加保存或提交动作。</p><p>转拼音只改变填写内容，不改变识别结果。录入字母前会确认 Caps Lock 已开启，保留大小写，完成后恢复原来的 Caps Lock 状态。</p>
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
            <template v-if="action.type === 'gender_branch'">
              <el-select v-model="action.field" :disabled="busy"><el-option v-for="f in allFields" :key="f.field_key" :label="f.label || f.field_key" :value="f.field_key" /></el-select>
              <el-button :disabled="busy" @click="openGenderDialog(action)">设置男/女流程（男 {{ (action.male_actions || []).length }} 步 / 女 {{ (action.female_actions || []).length }} 步）</el-button>
            </template>
            <template v-if="['click','double_click','input_field'].includes(action.type)"><el-input-number v-model="action.x" :disabled="busy" :min="0" :max="draft.hid.screen_width - 1" aria-label="X 坐标" /><el-input-number v-model="action.y" :disabled="busy" :min="0" :max="draft.hid.screen_height - 1" aria-label="Y 坐标" /></template>
            <template v-if="action.type === 'input_field'">
              <el-button :disabled="busy" @click="openCoordinates(action)">录入坐标确定</el-button>
              <el-checkbox :model-value="action.convert_to_pinyin ?? false" :disabled="busy" @update:model-value="action.convert_to_pinyin = $event">转字母（拼音）后录入</el-checkbox>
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
    <el-dialog v-model="genderDialog" title="性别分支点击流程" width="min(860px, 94vw)" :close-on-click-modal="false">
      <div v-if="genderTarget" class="gender-dialog-body">
        <div v-for="branch in genderBranches" :key="branch.key" class="gender-branch-box">
          <div class="gender-branch-head">
            <div>
              <strong>{{ branch.title }}</strong>
              <span class="muted-text" style="margin-left:8px;">{{ branch.hint }}</span>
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
                <div v-if="['click','double_click'].includes(row.type)" class="entry-coord-cell">
                  <el-input-number v-model="row.x" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_width - 1" controls-position="right" style="width:92px" />
                  <el-input-number v-model="row.y" size="small" :disabled="busy" :min="0" :max="draft.hid.screen_height - 1" controls-position="right" style="width:92px" />
                  <el-button size="small" :disabled="busy" @click="openCoordinates(row)">定位</el-button>
                </div>
                <div v-else-if="row.type === 'key' || row.type === 'hotkey'" class="entry-inline">
                  <el-input v-model="row.key" size="small" :disabled="busy" placeholder="如 down / enter / space" style="width:140px" />
                  <el-select v-if="row.type === 'hotkey'" v-model="row.modifiers" multiple size="small" :disabled="busy" placeholder="修饰键" style="width:140px">
                    <el-option v-for="m in ['ctrl','shift','alt','win']" :key="m" :value="m" :label="m" />
                  </el-select>
                </div>
                <div v-else-if="row.type === 'wait'" class="entry-inline">
                  <el-input-number v-model="row.milliseconds" size="small" :disabled="busy" :min="0" :max="60000" controls-position="right" style="width:110px" />
                  <span class="muted-text">毫秒</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="步后间隔(ms)" width="118">
              <template #default="{ row }">
                <el-input-number v-model="row.delay_after_ms" size="small" :disabled="busy" :min="0" :max="60000" controls-position="right" style="width:92px" />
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
        <el-button type="primary" @click="genderDialog = false">完成</el-button>
      </template>
    </el-dialog>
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
const genderDialog = ref(false), genderTarget = ref(null);
const qrTesting = ref(false), qrTestResult = ref(null), qrTestCode = ref(''), qrTestParamMode = ref('');
const qrFieldFilter = ref(''), qrOnlyNonEmpty = ref(true), qrAdvancedOpen = ref([]);
const rotations = [0,90,180,270], regionLabels = {left:'左',top:'上',right:'右',bottom:'下'};
const phaseNames = {starting:'正在启动',waiting_paper:'等待放纸',paper_moving:'纸张移动中',recognizing:'识别中',waiting_entry:'等待录入',entering:'录入中',complete:'完成',exception:'异常',disabled:'识别已关闭'};
const charTypes = {any:'不限',digits:'数字',alnum:'字母和数字',chinese:'中文'};
const derivedTypes = {copy:'复制',surname:'姓',given_name:'名',year:'出生年',month:'出生月',day:'出生日',uppercase:'大写',lowercase:'小写'};
const actionTypes = {input_field:'填写字段',gender_branch:'性别分支',click:'点击',double_click:'双击',key:'按键',hotkey:'组合键',wait:'等待',condition:'条件动作'};
const genderStepTypes = {click:'点击',double_click:'双击',key:'按键',hotkey:'组合键',wait:'等待'};
const genderBranches = [
  { key: 'male_actions', title: '如果为「男」执行', hint: '自动匹配：男 / 男性 / M / Male / 1' },
  { key: 'female_actions', title: '如果为「女」执行', hint: '自动匹配：女 / 女性 / F / Female / 2' },
];
const reasons = {camera_unavailable:'摄像头暂未就绪',waiting_stability:'等待纸张稳定',press_enter_to_recognize:'按 Enter 开始识别',usb_disconnected:'请连接电脑 USB',hid_disabled:'请启用带 HID 的 USB 模式',usb_busy:'USB 正在处理报告，请稍后按 Enter',field_validation_failed:'字段校验未通过，请检查识别或查询结果',configuration_changed:'配置已切换，请重新触发识别',hid_KeyboardFeedbackError:'键盘状态反馈未通过，本次填写已停止',entry_actions_not_configured:'请先配置填写动作',paper_removed:'申请单已取走',qr_not_found:'画面中未识别到二维码',qr_decoder_unavailable:'二维码解码库不可用',qr_api_not_configured:'未配置扫码查询接口地址',qr_api_failed:'扫码接口查询失败，请检查网络或配置',qr_patient_not_found:'接口未查到对应患者信息',source_mode_changed:'信息获取方式已切换',qr_reset:'已重置，请重新扫码'};
const defaultQrApi = () => ({endpoint:'',method:'GET',param_name:'patientId',item_param_name:'itemCodes',item_codes:'',hospital_code:'',timeout_seconds:5,include_barcodes:false,url_param:'',code_regex:'',field_mapping:{}});
const API_FIELD_LABELS = {
  patientName: '姓名', patientId: '患者 ID', sex: '性别', gender: '性别', age: '年龄',
  ageUnit: '年龄单位', birthday: '出生日期', birthDate: '出生日期', phone: '电话', mobile: '电话',
  idCard: '身份证号', hisExamNo: '申请单号', reportNo: '报告号', orderNo: '医嘱号',
  examItemName: '检查项目', examItemNames: '检查项目', examItemCode: '检查项目编码',
  examPartName: '检查部位', examParts: '检查部位', reqDeptName: '申请科室', reqDocName: '申请医生',
  executionDeptName: '执行科室', clinicalDiagnosisName: '临床诊断', clinicalSymptoms: '临床症状',
  patientSource: '患者来源', inpatientNo: '住院号', outpatientNo: '门诊号', visitCardNo: '就诊卡号',
  ward: '病区', bedNo: '床号', height: '身高', weight: '体重', visitId: '就诊次数',
  accnum: '检查号', deviceName: '设备名称', deviceAe: '设备编码', examState: '检查状态',
  patientNamePinyinSearch: '姓名拼音',
};
const DEFAULT_ALIAS_BY_API_PATH = {
  patientname: 'patient_name', name: 'patient_name', patient_name: 'patient_name',
  patientid: 'patient_id', patient_id: 'patient_id', cardno: 'patient_id',
  sex: 'sex', gender: 'sex', age: 'age', birthday: 'birthday', phone: 'phone',
  idcard: 'id_card', hisexamno: 'his_exam_no', reportno: 'report_no',
  inpatientno: 'inpatient_no', outpatientno: 'outpatient_no', visitcardno: 'visit_card_no',
  ward: 'ward', bedno: 'bed_no', examitemname: 'exam_item_name', examitemcode: 'exam_item_code',
  reqdeptname: 'req_dept_name', reqdocname: 'req_doc_name', clinicaldiagnosisname: 'clinical_diagnosis',
  patientsource: 'patient_source', visitid: 'visit_id', height: 'height', weight: 'weight',
};
const busy = computed(() => ['recognizing','waiting_entry','entering'].includes(status.value.phase));
const isQrMode = computed(() => (draft.value?.source_mode || 'ocr') === 'qr_api');
const phaseLabel = computed(() => {
  const phase = status.value.phase;
  if ((status.value.source_mode || draft.value?.source_mode) === 'qr_api') {
    if (phase === 'waiting_paper') return '等待扫码';
    if (phase === 'recognizing') return '扫码查询中';
  }
  return phaseNames[phase] || '正在启动';
});
const profile = computed(() => draft.value?.profiles.find(p => p.id === draft.value.active_profile));
const enabledProfileFields = computed(() => (profile.value?.fields || []).filter(f => f.enabled !== false));
const allFields = computed(() => [...(profile.value?.fields || []), ...(profile.value?.derived_fields || [])].filter(f => f.enabled !== false));
const reasonText = computed(() => {
  if (status.value.reason === 'press_enter_to_recognize' && (status.value.source_mode || draft.value?.source_mode) === 'qr_api') {
    return '按 Enter 开始扫码';
  }
  return reasons[status.value.reason] || status.value.reason || '';
});
const fieldLabelMap = computed(() => {
  const map = { ...(status.value.field_labels || {}) };
  for (const item of [...(profile.value?.fields || []), ...(profile.value?.derived_fields || [])]) {
    if (item?.field_key) map[item.field_key] = item.label || item.field_key;
  }
  return map;
});
const resultRows = computed(() => Object.entries(status.value.fields || {}).map(([key,item]) => ({name:fieldLabelMap.value[key] || key,value:item.value,score:Math.round((item.probability || 0)*100)+'%'})));
const qrTestStatusText = computed(() => {
  const map = {accepted:'查询成功',no_code:'未识别到二维码',not_found:'未查到患者信息',review_required:'必填字段缺失',error:'查询失败'};
  return map[qrTestResult.value?.status] || qrTestResult.value?.status || '';
});
const qrParamModeLabel = computed(() => {
  const p = draft.value?.qr_api?.param_name || 'patientId';
  if (p === 'patientId') return '患者 ID (patientId)';
  if (p === 'hisExamNo') return '检查单号 (hisExamNo)';
  if (p === 'reportNo') return '报告单号 (reportNo)';
  if (p === 'patientId,hisExamNo,reportNo') return '自动（患者 ID / 检查单号）';
  return p;
});
const qrTestPlaceholder = computed(() => {
  const mode = qrTestParamMode.value || draft.value?.qr_api?.param_name || 'patientId';
  if (mode === 'hisExamNo') return '输入检查单号（hisExamNo）';
  if (mode === 'reportNo') return '输入报告单号（reportNo）';
  if (mode.includes(',')) return '输入患者 ID 或检查单号';
  return `输入患者 ID（${mode}），如 60019825336`;
});
const qrTestFieldRows = computed(() => Object.entries(qrTestResult.value?.fields || {}).map(([key, item]) => ({
  name: fieldLabelMap.value[key] || key,
  value: item.value,
  relation: item.relation || '',
})));
const qrTestRecordFields = computed(() => qrTestResult.value?.record_fields || []);
const filteredQrRecordFields = computed(() => {
  const kw = qrFieldFilter.value.trim().toLowerCase();
  return qrTestRecordFields.value.filter(item => {
    if (qrOnlyNonEmpty.value && !String(item.value || '').trim()) return false;
    if (!kw) return true;
    return item.path.toLowerCase().includes(kw) || String(item.value || '').toLowerCase().includes(kw);
  });
});
function suggestFieldKey(apiPath) {
  const cleaned = String(apiPath || '').trim();
  const direct = DEFAULT_ALIAS_BY_API_PATH[cleaned.toLowerCase()];
  if (direct) return direct;
  let snake = cleaned
    .replace(/\./g, '_')
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[^A-Za-z0-9_]+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_+|_+$/g, '')
    .toLowerCase();
  if (!snake || !/^[a-z]/.test(snake)) snake = 'api_' + (snake || 'field');
  return snake.slice(0, 64);
}
function suggestFieldLabel(apiPath) {
  const leaf = String(apiPath || '').split('.').pop() || apiPath;
  return API_FIELD_LABELS[apiPath] || API_FIELD_LABELS[leaf] || leaf;
}
function mappedFieldForApiPath(apiPath) {
  if (!profile.value || !draft.value?.qr_api) return null;
  const mapping = draft.value.qr_api.field_mapping || {};
  for (const field of profile.value.fields) {
    if (field.enabled === false) continue;
    if (mapping[field.field_key] === apiPath) return field;
  }
  const expectedKey = DEFAULT_ALIAS_BY_API_PATH[String(apiPath || '').toLowerCase()];
  if (expectedKey) {
    const found = profile.value.fields.find(f => f.enabled !== false && f.field_key === expectedKey && !mapping[f.field_key]);
    if (found) return found;
  }
  const snake = suggestFieldKey(apiPath);
  return profile.value.fields.find(f => f.enabled !== false && f.field_key === snake && !mapping[f.field_key]) || null;
}
function ensureFieldForApiPath(apiPath) {
  if (!profile.value || !draft.value?.qr_api) return null;
  const existing = mappedFieldForApiPath(apiPath);
  if (existing) {
    draft.value.qr_api.field_mapping[existing.field_key] = apiPath;
    return existing;
  }
  let fieldKey = suggestFieldKey(apiPath);
  const usedKeys = new Set([
    ...profile.value.fields.map(f => f.field_key),
    ...profile.value.derived_fields.map(f => f.field_key),
  ]);
  const baseKey = fieldKey;
  let suffix = 2;
  while (usedKeys.has(fieldKey)) {
    fieldKey = `${baseKey.slice(0, 58)}_${suffix++}`;
  }
  const label = suggestFieldLabel(apiPath);
  const created = {
    field_key: fieldKey,
    label,
    label_aliases: [label],
    enabled: true,
    required: false,
    position: 'right_then_below',
    char_type: 'any',
    fixed_length: 0,
    min_ocr_score: 0.65,
    max_distance: 0.25,
    min_length: 0,
    max_length: 4096,
    regex: '',
    roi: [0, 0, 1, 1],
  };
  profile.value.fields.push(created);
  draft.value.qr_api.field_mapping[fieldKey] = apiPath;
  return created;
}
function mapReturnedField(row) {
  const field = ensureFieldForApiPath(row.path);
  if (!field) return;
  ElMessage.success(`已将 ${row.path} 映射到字段「${field.label}」（${field.field_key}）`);
}
function addActionForFieldKey(fieldKey, convertToPinyin = false) {
  if (!profile.value) return;
  profile.value.actions.push({
    type: 'input_field',
    field: fieldKey,
    x: 0,
    y: 0,
    convert_to_pinyin: Boolean(convertToPinyin),
    pinyin_spacing: 'joined',
    delay_after_ms: draft.value?.hid?.action_delay_ms ?? 150,
  });
}
function addReturnedFieldToEntry(row, convertToPinyin = false) {
  const field = ensureFieldForApiPath(row.path);
  if (!field) return;
  if (isGenderField(row.path) || isGenderField(field.field_key)) {
    const branchAction = createGenderBranchAction(field.field_key);
    profile.value.actions.push(branchAction);
    openGenderDialog(branchAction);
    ElMessage.success(`已为「${field.label}」创建性别分支，请分别定位男 / 女点击步骤并保存配置`);
    return;
  }
  addActionForFieldKey(field.field_key, convertToPinyin);
  ElMessage.success(
    convertToPinyin
      ? `已将「${field.label}」加入录入列表（已开启转字母），请设置坐标并保存配置`
      : `已将「${field.label}」加入录入列表，请设置坐标并保存配置`
  );
}
function isGenderField(name) {
  const key = String(name || '').split('.').pop().toLowerCase();
  return ['sex', 'gender', 'patientsex', 'patient_sex'].includes(key);
}
function createGenderBranchAction(fieldKey) {
  const delay = draft.value?.hid?.action_delay_ms ?? 150;
  return {
    type: 'gender_branch',
    field: fieldKey,
    male_actions: [{ type: 'click', x: 0, y: 0, delay_after_ms: delay }],
    female_actions: [{ type: 'click', x: 0, y: 0, delay_after_ms: delay }],
    delay_after_ms: 0,
  };
}
function addGenderBranchAction() {
  if (!profile.value) return;
  let field = profile.value.fields.find(f => f.enabled !== false && isGenderField(f.field_key));
  if (!field) {
    field = ensureFieldForApiPath('sex');
  }
  const branchAction = createGenderBranchAction(field?.field_key || allFields.value[0]?.field_key || '');
  profile.value.actions.push(branchAction);
  openGenderDialog(branchAction);
}
function openGenderDialog(action) {
  normalizeAction(action);
  genderTarget.value = action;
  genderDialog.value = true;
}
function addGenderStep(branchKey, stepType) {
  if (!genderTarget.value) return;
  const delay = draft.value?.hid?.action_delay_ms ?? 150;
  const step = { type: stepType, x: 0, y: 0, key: 'down', modifiers: [], milliseconds: 200, delay_after_ms: delay };
  genderTarget.value[branchKey].push(step);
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
    { type: 'click', x: 0, y: 0, delay_after_ms: delay },
    { type: 'click', x: 0, y: 0, delay_after_ms: delay },
  ];
}
function copyMaleToFemale() {
  if (!genderTarget.value) return;
  genderTarget.value.female_actions = JSON.parse(JSON.stringify(genderTarget.value.male_actions || []));
  ElMessage.success('已复制男流程结构，请修改女选项的坐标或按键');
}
function addQrInputAction() {
  const first = allFields.value[0]?.field_key || profile.value?.fields?.[0]?.field_key || '';
  addActionForFieldKey(first, false);
}
function isApiPathInActions(apiPath) {
  if (!profile.value) return false;
  const mapped = mappedFieldForApiPath(apiPath);
  if (!mapped) return false;
  return profile.value.actions.some(a => ['input_field', 'gender_branch'].includes(a.type) && a.field === mapped.field_key);
}
function fieldApiSource(fieldKey) {
  if (!fieldKey) return '';
  const explicit = draft.value?.qr_api?.field_mapping?.[fieldKey];
  if (explicit) return explicit;
  const derived = profile.value?.derived_fields?.find(d => d.field_key === fieldKey);
  if (derived) return `派生自 ${fieldLabelMap.value[derived.source] || derived.source}`;
  return '';
}
function normalizeGenderValue(raw) {
  const text = String(raw || '').trim().toLowerCase();
  if (['男', '男性', 'm', 'male', '1'].includes(text)) return 'male';
  if (['女', '女性', 'f', 'female', '2'].includes(text)) return 'female';
  return '';
}
function actionPreviewText(action) {
  if (!action || !['input_field', 'gender_branch'].includes(action.type) || !action.field || !qrTestResult.value) return '';
  const previews = qrTestResult.value.field_previews || {};
  let info = previews[action.field];
  if (!info) {
    const mappedPath = draft.value?.qr_api?.field_mapping?.[action.field];
    if (mappedPath === '$qr_code') {
      const v = String(qrTestResult.value.matched_code || '');
      if (v) info = { value: v, pinyin_joined: v, pinyin_syllables: v };
    } else if (mappedPath) {
      const found = qrTestRecordFields.value.find(item => item.path === mappedPath);
      if (found) info = found;
    }
  }
  if (!info || !info.value) return '';
  if (action.type === 'gender_branch') {
    const g = normalizeGenderValue(info.value);
    if (g === 'male') return `${info.value} → 男流程（${(action.male_actions || []).length} 步）`;
    if (g === 'female') return `${info.value} → 女流程（${(action.female_actions || []).length} 步）`;
    return `${info.value} → 未命中`;
  }
  if (action.convert_to_pinyin) {
    return action.pinyin_spacing === 'syllables' ? info.pinyin_syllables : info.pinyin_joined;
  }
  return info.value;
}
function normalizeDraft(config){
  config.preview_enabled = config.preview_enabled !== false;
  config.source_mode = config.source_mode === 'qr_api' ? 'qr_api' : 'ocr';
  config.qr_api = { ...defaultQrApi(), ...(config.qr_api || {}), field_mapping: { ...((config.qr_api && config.qr_api.field_mapping) || {}) } };
  config.profiles.forEach(p=>p.fields.forEach(f=>{f.roi ||= [0,0,1,1];f.regex ||= '';f.max_distance ??= .25;f.min_length ??= 0;f.max_length ??= 4096;}));
  return config;
}
function setQrMapping(fieldKey, val){
  if (!draft.value?.qr_api) return;
  const cleaned = String(val || '').trim();
  if (cleaned) draft.value.qr_api.field_mapping[fieldKey] = cleaned;
  else delete draft.value.qr_api.field_mapping[fieldKey];
}
async function load(){loading.value=true;try{const [c,s]=await Promise.all([api.get('/api/recognition/config'),api.get('/api/recognition/status')]);draft.value=normalizeDraft(c.data.config);status.value=s.data;await loadHistory();}catch(e){ElMessage.error(errorMessage(e));}finally{loading.value=false;}}
async function save(){saving.value=true;try{const r=await api.put('/api/recognition/config',draft.value);draft.value=normalizeDraft(r.data.config);ElMessage.success('配置已保存');}catch(e){ElMessage.error(errorMessage(e));}finally{saving.value=false;}}
async function saveReportSwitch(){try{const r=await api.get('/api/recognition/config');r.data.config.report_enabled=draft.value.report_enabled;await api.put('/api/recognition/config',r.data.config);ElMessage.success('报告上传开关已更新');}catch(e){draft.value.report_enabled=!draft.value.report_enabled;ElMessage.error(errorMessage(e));}}
async function saveRecognitionSwitch(){try{const r=await api.get('/api/recognition/config');r.data.config.enabled=draft.value.enabled;await api.put('/api/recognition/config',r.data.config);ElMessage.success(draft.value.enabled?'识别录入已启用':'识别录入已关闭；已开始的填写继续完成');}catch(e){draft.value.enabled=!draft.value.enabled;ElMessage.error(errorMessage(e));}}
async function savePreviewSwitch(){try{const r=await api.get('/api/recognition/config');r.data.config.preview_enabled=draft.value.preview_enabled;await api.put('/api/recognition/config',r.data.config);ElMessage.success(draft.value.preview_enabled?'摄像头预览已开启':'摄像头预览已关闭');}catch(e){draft.value.preview_enabled=!draft.value.preview_enabled;ElMessage.error(errorMessage(e));}}
async function saveSourceMode(nextMode){
  const previous = draft.value.source_mode;
  draft.value.source_mode = nextMode;
  try{
    const r = await api.get('/api/recognition/config');
    r.data.config.source_mode = nextMode;
    await api.put('/api/recognition/config', r.data.config);
    ElMessage.success(nextMode === 'qr_api' ? '已切换为：摄像头扫码 + 接口查询' : '已切换为：摄像头 OCR 识别');
  }catch(e){
    draft.value.source_mode = previous;
    ElMessage.error(errorMessage(e));
  }
}
async function runQrTest(){
  qrTesting.value = true;
  try{
    const r = await api.post('/api/recognition/qr-test', { config: draft.value });
    qrTestResult.value = r.data;
  }catch(e){
    ElMessage.error(errorMessage(e));
  }finally{
    qrTesting.value = false;
  }
}
async function runQrDirectTest(){
  const code = qrTestCode.value.trim();
  if (!code) {
    ElMessage.warning('请先输入测试用的患者 ID 或检查单号');
    return;
  }
  qrTesting.value = true;
  try{
    const payload = { config: draft.value, code };
    if (qrTestParamMode.value) payload.param_name = qrTestParamMode.value;
    const r = await api.post('/api/recognition/qr-test', payload);
    qrTestResult.value = r.data;
  }catch(e){
    ElMessage.error(errorMessage(e));
  }finally{
    qrTesting.value = false;
  }
}
async function resetQrRound(){
  try{
    const r = await api.post('/api/recognition/qr-reset');
    status.value = r.data;
    ElMessage.success('已重置扫码状态');
  }catch(e){
    ElMessage.error(errorMessage(e));
  }
}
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
function normalizeAction(a){a.x ||= 0;a.y ||= 0;a.key ||= 'tab';a.modifiers ||= [];a.milliseconds ||= 0;a.field ||= profile.value.fields[0]?.field_key || '';a.equals ||= '';a.action ||= {type:'key',key:'tab'};if(a.type==='gender_branch'){a.male_actions ||= [{type:'click',x:0,y:0,delay_after_ms:150}];a.female_actions ||= [{type:'click',x:0,y:0,delay_after_ms:150}];a.delay_after_ms ??= 0;}}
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
.qr-code-line{margin:8px 0 4px}
.qr-shortcut-info{display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:13px}
.qr-basic-form{margin-top:10px}
.qr-advanced-collapse{margin:6px 0 14px;border-top:none}
.qr-test-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding-top:14px;border-top:1px solid #ebeef5}
.qr-test-mode-select{width:200px}
.qr-test-code-input{flex:1;min-width:220px;max-width:340px}
.qr-test-result{margin-top:14px;padding:12px 14px;border:1px solid #e4eaf0;border-radius:6px;background:#fafcfe}
.qr-test-head{display:flex;align-items:center;justify-content:space-between;gap:10px}
.qr-test-summary{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px}
.qr-test-meta{margin:6px 0 0;font-size:12px;color:#6b7c87;word-break:break-all}
.qr-test-error{margin:6px 0 0;font-size:13px;color:#c45656}
.qr-returned-section{margin-top:12px}
.qr-returned-toolbar{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px}
.qr-sub-title{font-size:13px;font-weight:600;color:#2c3e50}
.qr-returned-filters{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.field-label-main{font-weight:500;margin-right:6px}
.field-path-sub{font-size:12px;color:#7b8a97}
.pinyin-hint{margin-left:8px;font-size:12px;color:#6b7c87}
.muted-text{color:#7b8a97;font-size:13px}
.qr-entry-top{margin-bottom:12px}
.qr-entry-toolbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.qr-screen-inline{display:flex;align-items:center;gap:8px;font-size:13px;color:#47616d}
.qr-entry-table{width:100%}
.entry-field-cell{display:flex;flex-direction:column;gap:4px}
.field-source-hint{font-size:11px;color:#7b8a97}
.entry-inline,.entry-coord-cell,.entry-pinyin-cell{display:flex;align-items:center;gap:6px}
.entry-preview-val{font-size:12px;color:#2b6a4e}
.gender-dialog-body{display:flex;flex-direction:column;gap:16px}
.gender-branch-box{padding:12px 14px;border:1px solid #e4eaf0;border-radius:6px;background:#fafcfe}
.gender-branch-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.gender-branch-btns{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
@media(max-width:850px){.qr-test-mode-select,.qr-test-code-input{width:100%;max-width:none}}
</style>
