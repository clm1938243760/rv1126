# RV1126B Gateway Changelog (AI Context Specification)

Purpose: Machine-oriented, high-density release ledger for coding agents working on `rv1126` (`gadget-msc-printer` / `rv1126b-report-gateway`). Covers `v1.0` through `v1.3.2` with exact commits, config keys, API contracts, native artifacts, invariants, and test anchors.

## 0. Version Index

| Tag | SemVer | Date | Commit | Parent Baseline | Primary Scope |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `v1.3.2` | `1.3.2` | `2026-12-15` | `v1.3.2` | `b2c4a82` (`v1.3.1`) | Capture-time paper corner precision upgrade (stability window `MedianCorners()`, hardware RGA `CropResizeNv12ToBgr()`, aspect-preserving real-image square crop + 4-way TTA median fusion with geometric guardrails), OCR split label/value & `fixed_roi` `[0,1]->[0,1000]` resolver fixes, single-radio Wi-Fi hotspot fallback (`wlan1`->`wlan0`), `rfkill unblock` readiness wait & 2.4GHz `band bg` |
| `v1.3.1` | `1.3.1` | `2026-12-11` | `v1.3.1` | `7647ea3` (`v1.3.0`) | 3rd parallel source mode `hid_scanner` (pure USB HID barcode scanner direct query, sharing `qr_api`/`qr_profile`/`screen_guard` with `qr_api`), mode-linked camera service stop/start + 5Hz controller/screen throttling & mtime config caching, `EV_LED` CapsLock/NumLock handshake reply under `EVIOCGRAB`, `fbcon` detach & `getty@tty1` disable preventing console login overlay on `/dev/fb0`, 3-way Web UI switcher + scanner device panel |
| `v1.3.0` | `1.3.0` | `2026-12-09` | `7647ea3` | `7218099` (`v1.2.1`) | HDMI capture-card Screen Guard (`fullscreen` / `window` + `libscreen_match.so`), on-board screen Plan A+B live probe & top-right pill, Web UI standardization (`ScreenWorkbench`, `KeyPicker`, `HelpTip`, dynamic open tabs, separated OCR/QR configs), `NumLock` Alt+Hex Chinese input fix |
| `v1.2.1` | `1.2.1` | `2026-12-09` | `85cf3f9` | `c188348` (`v1.2`) | Zero-unplug read-only FAT12/16/32 MSC extraction (`fat_reader.py`), torn-write & payload completeness guards, `zero_unplug_readonly: true`, `rebind_delay_seconds: 0.0`, Web MSC mode switch |
| `v1.2` | `1.2.0` | `2026-12-04` | `c188348` | `e16217b` (`v1.1`) | Native RKNN+RGA+ZXing QR scan-to-query mode, Web QR config UI, `gender_branch` HID flow, MSC 5s rebind delay, self-contained `libZXing.so.3` offline zip |
| `v1.1` | `1.1.0` | `2026-12-03` | `e16217b` | `7c92cd0` (`v1.0`) | HTTP `202` audited/multi-application handling + `select-application`, `205` stop-retry, `IsDoctorSelect` XML/UI toggle, Web camera preview switch |
| `v1.0` | `1.0.0` | `2026-12-02` | `7c92cd0` | `93e5be5` | Terminal binding & `deviceCode` sync, `hospitalCode` header, retry XML refresh, FibroScan `.fibx` PDF extraction, Wi-Fi/hotspot fixes, fixed surname/given_name derived fields, MSC 2-3s latency tuning |

Remotes synced through `v1.3.2`:
- `origin`: `https://github.com/clm1938243760/rv1126.git`
- `gitlab`: `https://gitlab.dev.jvlei.com/chenliming/vision-box-rv1126b.git`

Version bump touchpoints (keep all synchronized on release):
- `pyproject.toml` (`[project].version`)
- `portal/portal/package.json` (`version`)
- `src/gadget_msc_printer/config.py` (`TerminalRegisterConfig.client_version`)
- `src/gadget_msc_printer/terminal_register.py` (`DEFAULT_CLIENT_VERSION`)
- `portal/portal/src/views/gateway/ConfigView.vue` (`regForm.client_version` placeholder/defaults)
- `tests/test_release_version.py` (`application_version()`)

---

## 0.2 Release `v1.3.2` (`1.3.2`, Tag `v1.3.2`, 2026-12-15)

### Capture-Time Paper Corner Refinement (`camera/native/`)
- `include/paper_stability.h`, `src/paper_stability.cc`: record `corner_history_` (up to 16 frames) across the stable window and expose `has_corner_history()` / `MedianCorners()` to eliminate single-frame corner jitter.
- `include/rga_preprocessor.h`, `src/rga_preprocessor.cc`: added `CropResizeNv12ToBgr(frame, crop, width, height)` using hardware RGA `improcess` for single-step even-aligned 4K NV12 crop + resize to `256x256`.
- Added `include/paper_corner_refiner.h` & `src/paper_corner_refiner.cc` (linked into `rk3568_pipeline_core` in `CMakeLists.txt`):
  - `BuildCoarseToFineCrop(coarse, margin_ratio=0.15)`: aspect-preserving real-image square crop (no synthetic letterbox borders) clamped and even-aligned for RGA NV12.
  - `BuildTtaRotations(primary_rotation, tta_modes)`, `MapCropDetectionToFrame()`, `AlignQuadOrder()` (cyclic shift + winding normalization), `AcceptRefinedQuad()` (strict convexity, winding match, area ratio `[0.60, 1.65]`, max/mean corner shift vs diagonal), and `FuseRefinedCandidates()` (coordinate-wise median with safe coarse fallback).
- `src/native_pipeline_service.cc`: executes median + Stage-2 4-way TTA (`0/90/180/270`) once when `stability.triggered` fires (0 ms idle overhead; env knobs `PAPER_REFINE_ENABLED=1`, `PAPER_REFINE_TTA_MODES=4`) and keeps `live-detection.json` synced to `locked_refined_detection` while locked.
- Tests: added `TestMedianCornersAndRefiner()` in `camera/native/tests/paper_stability_test.cc`; cross-compiled via `scripts/build_rv1126b_native.sh` and verified on board (`rk3568_pipeline_core_tests` passed).

### OCR Split Label/Value & `fixed_roi` Resolver (`camera/report_parser/src/rk3588_report_parser/rule_field_resolver.py`)
- Normalized `fixed_roi` boxes from Web UI `[0, 1]` coordinates into `[0, 1000]` matching `spans.py`, switched inclusion to `IoA >= 0.5`, excluded standalone `xxx:` label stubs inside `fixed_roi`, and added `char_type="chinese"`.
- Relaxed label anchor score floor (`min(min_ocr_score, 0.30)`) while preserving `min_ocr_score` on value spans and reporting value span probability.
- Added case/whitespace/punctuation-tolerant label matching, leading-colon stripping on adjacent value spans, geometric same-row relation without requiring identical `line_id`, split-label/split-value merging, and cross-field label barriers.
- Tests: expanded `tests/test_intake.py` with 5 resolver regression tests.

### Single-Radio Wi-Fi Hotspot Fix (`src/gadget_msc_printer/wifi_manager.py`)
- Added `_resolve_hotspot_device()` (prefers configured `wlan1` when present on dual-radio boards; falls back to available managed radio `wlan0` on single-radio RV1126B), `_connection_interface_name()`, and `_ensure_wifi_device_ready(..., stop_hotspot=False)` (runs `rfkill unblock wifi`, `nmcli radio wifi on`, and polls up to 5s until device leaves `unavailable`).
- `configure_hotspot()` explicitly sets `802-11-wireless.band bg` (2.4GHz) and `set_hotspot()` reconfigures existing profiles if bound to a stale interface name.
- Tests: added `test_hotspot_falls_back_to_wlan0_and_unblocks_rfkill_on_single_radio` in `tests/test_wifi_manager.py`; updated `tests/test_release_version.py` (`1.3.2`).

---

## 0.3 Release `v1.3.1` (`1.3.1`, Tag `v1.3.1`, 2026-12-11)

### Pure USB HID Barcode Scanner Mode (`hid_scanner.py`, `intake/config.py`, `intake/controller.py`, `intake/web.py`)
- Added `src/gadget_msc_printer/intake/hid_scanner.py` (`EvdevBarcodeAssembler`, `discover_hid_scanners`, `resolve_hid_scanner`, `HidScannerReader`):
  - Pure-Python Linux `evdev` reader managed in-process by `IntakeController` (no extra systemd service required; hotplug reconnect every 1s; instant wakeup via pipe on mode/device change).
  - Auto-discovers USB HID keyboard scanners via `/dev/input/by-id/*-event-kbd` and `/sys/class/input/event*` (`bustype=0003`), automatically excluding the physical confirmation button (`514c:8850` and `/run/rv1126b-gateway/button.json` resolved device).
  - Opens `/dev/input/event*` with `O_RDWR` + `EVIOCGRAB` and writes `EV_LED` + `SYN_REPORT` replies for `KEY_CAPSLOCK`/`KEY_NUMLOCK`/`KEY_SCROLLLOCK` so scanners performing CapsLock LED handshakes (e.g. `2f50:0301 USBKey Chip USBKey Module`) never stall.
  - Supports full US-QWERTY + Shift + CapsLock + Keypad + Backspace decoding, immediate flush on `KEY_ENTER`/`KEY_KPENTER`, and 350ms idle-flush fallback for suffix-less scanners.
- Config & Mode Sharing (`src/gadget_msc_printer/intake/config.py`):
  - `SOURCE_MODES = ('ocr', 'qr_api', 'hid_scanner')`, `QR_QUERY_SOURCE_MODES = ('qr_api', 'hid_scanner')`, `is_qr_query_mode()`.
  - Added `hid_scanner: {'device': 'auto'}` section (backward-compatible with existing `recognition.json`).
  - `active_mode_profile()` returns `qr_profile` for both `qr_api` and `hid_scanner`, sharing `qr_api` query settings, `qr_profile` fields/derived fields/actions, and `screen_guard`.
- Controller & Web API (`src/gadget_msc_printer/intake/controller.py`, `intake/web.py`):
  - `handle_hid_scanner_code()` runs immediate query via shared `extract_candidates()` + `qr_querier()` + `map_record_to_fields()` -> `waiting_entry`, overwriting any prior non-entering state with no camera cooldown; `observe()` and `press()` do not require `camera_fresh`/`camera_ready` in `hid_scanner` mode; `publish_control()` keeps `RECOGNITION_ENABLED=0` and `QR_SCAN_ENABLED=0`.
  - `save_config()` allows switching `source_mode` and `hid_scanner` anytime while `phase != 'entering'`.
  - Added `GET /api/recognition/hid-scanner/devices`; `snapshot()` publishes `hid_scanner` connection/device/scan metadata.
- Small Screen & Framebuffer Console Fix (`src/gadget_msc_printer/intake/screen.py`, `scripts/install_rv1126b.py`):
  - Added `hid_scanner` screen states (`请用扫码枪扫码`, `扫码枪未连接`, `扫码查询中`, `录入完成，可继续扫码`, `条码格式不匹配`).
  - Added `detach_fbcon()` at startup in `screen.py` (unbinding `/sys/class/vtconsole/vtcon*` framebuffer console from `/dev/fb0`) and disabled `getty@tty1.service` in `install_rv1126b.py --activate` so `tty1` login prompts can never overwrite the status screen.
- Web UI (`portal/portal/src/views/gateway/RecognitionView.vue`, `components/CameraPreview.vue`, `ConfigView.vue`):
  - Upgraded top `获取方式` to 3 parallel radio buttons (`摄像头 OCR` / `摄像头轮询扫码` / `扫码枪直接扫码`), shared `扫码接口与字段` & `录入流程` tabs for both scan modes, and added live `HID 扫码枪状态` panel with device selector & refresh.
- Mode-Linked Camera Control & 5Hz Power/Thermal Optimization (`intake/controller.py`, `intake/web.py`, `intake/config.py`, `intake/screen.py`, `physical_print.py`):
  - Added `IntakeController.sync_camera_service()` (guarded by `_service_lock` + 3s startup settle check): stops `rv1126b-gateway-preview.service` & `rv1126b-gateway-camera.service` in `hid_scanner` mode and restarts them automatically when switching back to `ocr` / `qr_api`.
  - Throttled `IntakeController.run_loop()` from 20Hz (`0.05s`) to 5Hz (`0.2s`, `OBSERVE_STALE_SECONDS=0.6`), coalesced `status.json` writes via `_write_status_if_needed()` (immediate on state change, 1s heartbeat), skipped camera status file reads in `hid_scanner` mode, and mtime-cached `button.json`.
  - Mtime-cached `report_enabled()` in `intake/config.py`, mtime-cached `display_rotation` + throttled `screen.py` to 5Hz (`0.2s`), and made disabled `PhysicalPrintWorker.run()` sleep 5s instead of 0.5s.
- Tests: added `tests/test_hid_scanner.py` (9 cases); updated `tests/test_release_version.py` (`1.3.1`).

---

## 0.4 Release `v1.3.0` (`1.3.0`, Tag `v1.3.0`, 2026-12-09)

### Screen Guard & Capture Card (`screen_guard.py`, `screen_match_c.c`, `intake/web.py`, `intake/config.py`)
- Added `src/gadget_msc_printer/intake/screen_guard.py` (`ScreenGuardManager`, `CaptureCardReader`, `match_screen_image`, `apply_action_offset`, `discover_capture_devices`, `resolve_capture_device`) and native C accelerator `camera/native/src/screen_match_c.c` (`camera/bin/libscreen_match.so`, built by `scripts/build_rv1126b_native.sh`) with pure-Python fallback.
- MS2109 HDMI capture pipeline uses `1920x1080@20fps` MJPEG stream-copy to avoid tearing and keep CPU low, discarding ~1.2s cold-start blank sync frames automatically.
- Supports two matching modes under `screen_guard` in `recognition.json`:
  - `fullscreen`: Multi-ROI gray NCC + Sobel edge template matching.
  - `window`: `locator` anchor search to compute `(dx, dy)` window displacement + `verify` anchor confirmation + `apply_action_offset()` shifting all HID click coordinates with screen-bounds enforcement (`screen_window_out_of_bounds`).
- Added Web APIs in `src/gadget_msc_printer/intake/web.py`:
  - `GET /api/recognition/screen-guard/devices`
  - `GET /api/recognition/screen-guard/frame`
  - `POST /api/recognition/screen-guard/capture-template`
  - `GET /api/recognition/screen-guard/template`
  - `POST /api/recognition/screen-guard/test`

### On-Board Small Screen Plan A + B (`intake/controller.py`, `intake/screen.py`)
- **Plan A (Press-Time Feedback & Block)**: `press()` guards against double-press (`_sg_checking`), flushes `reason="screen_checking"` immediately (blue `画面校验中`), and on failure renders red block titles + rounded hint banners for `screen_mismatch`, `screen_window_out_of_bounds`, `screen_capture_unavailable`, `screen_template_missing`, and `screen_anchors_empty`.
- **Plan B (1s Live Background Probe & Top-Right Pill)**: `_maybe_schedule_screen_guard_probe()` runs at 1s intervals **only** during `waiting_entry` when `screen_guard.enabled=True` (zero CPU in standby), publishes `screen_guard_enabled` & `screen_guard_live` in `/run/rv1126b-gateway/status.json`, renders a top-right live pill (`● 画面就绪` / `● 校验中` / `● 非录入页` / `● 窗口超界` / `● 无采集信号` / `● 未配校验`) aligned with the 4-bar progress rail and left of `1 / 2` (avoiding collision with bottom-left `正在扫码` and bottom-right `报告上传`), and auto-clears red block states once the operator returns to the registration screen.

### Web UI Standardization & HID Fixes
- `portal/portal/src/layout/GatewayLayout.vue`, `assets/styles/gateway.scss`, and all gateway views: unified styling, dynamic top bar showing only opened tabs, and `<HelpTip />` (`components/HelpTip.vue`) hover tooltips.
- `portal/portal/src/views/gateway/RecognitionView.vue` + `components/ScreenWorkbench.vue` + `components/KeyPicker.vue`: single left menu entry (`识别录入`) with top `OCR` / `扫码` switcher, separated OCR vs QR field/action configs, shared screen workbench (template capture, anchor drawing, relative-to-window picking + legacy absolute coordinates), and dropdown/key-capture `KeyPicker`.
- `src/gadget_msc_printer/hid_runtime/hid_output.py` & `src/gadget_msc_printer/intake/hid.py`: added `KEY_NUMLOCK`, `_get_numlock()`, `_wait_numlock()`, `insert` & `f1`–`f12` in `NAMED_KEY`, and temporary `NumLock` enable/restore around `alt_numpad_hex` non-ASCII input so Chinese entry works even when host `NumLock` is off.
- Tests: added `tests/test_screen_guard.py`; updated `tests/test_intake_screen.py`, `tests/test_intake_hid.py`, `tests/test_qr_query.py`, `tests/test_release_version.py`.

---

## 0.5 Release `v1.2.1` (`1.2.1`, Commit `85cf3f9`, 2026-12-09)

### Root Cause & Fix Summary
- Root cause of host freeze (e.g., FibroScan liver elastography freezing on "End Exam"): `MscMonitor._extract_cycle_locked()` previously unbound `UDC` (surprise-removing both MSC and HID in `msc_hid` mode) on any `ums_shared.img` `mtime` change (including Windows `System Volume Information` / dirty-bit metadata writes); `v1.2`'s `rebind_delay_seconds=5.0` lengthened the offline window from ~0.8s to ~6s, turning intermittent host PnP/UI hangs into deterministic freezes.
- Fix: Introduced strictly read-only userspace FAT parsing (`src/gadget_msc_printer/fat_reader.py`) so `MscMonitor` extracts new reports directly from `ums_shared.img` page cache without touching `UDC`, `lun.0/file`, `losetup`, `mount`, or `usb_lock`.

### Code, Config & API Contracts
- Added `src/gadget_msc_printer/fat_reader.py` (`FatImageReader`, `FatFileEntry`, `FatReadError`, `UnsupportedFilesystemError`, `FatIncompleteError`): supports MBR (including `start=32, type=0x0c`) and superfloppy volumes, FAT12/16/32, VFAT UTF-16LE long filenames (Chinese), nested subdirectories, and cluster-chain bounds/loop/truncation checks.
- Updated `src/gadget_msc_printer/msc_monitor.py`:
  - When `zero_unplug_readonly=True` and `auto_delete=False`: runs `_extract_readonly_or_fallback()` with zero USB/UDC disruption, `mtime` torn-write detection, and `_is_payload_complete()` (`.fibx` ZIP `testzip()`, `.pdf` `%%EOF`, PNG `IEND`, JPEG `0xFFD9`), deferring incomplete writes cleanly.
  - Protected files are backed up read-only without unbinding; only falls back to writable cycle if a protected file is missing and needs restoration.
  - When `auto_delete=True` and `zero_unplug_readonly=True`: runs read-only pre-scan first and skips UDC unbind if only host metadata changed with no new reports.
- Config keys (`src/gadget_msc_printer/config.py`, `config.example.yaml`):
  - `msc.zero_unplug_readonly`: `bool = True` (default enabled; legacy `config.yaml` missing this key automatically inherits `True`).
  - `msc.rebind_delay_seconds`: default reverted from `5.0` to `0.0`.
  - `config.example.yaml` `msc.image_size_mb`: `512`.
- Web API & UI (`src/gadget_msc_printer/web.py`, `portal/portal/src/views/gateway/MscConfigView.vue`):
  - `GET /api/msc/config` returns `zero_unplug_readonly` and `readonly_active`.
  - `PUT /api/msc/config` accepts boolean `zero_unplug_readonly` and restarts collector when changed.
  - UI adds `采集方式` summary (`零拔插只读采集` / `拔插读写采集`) and `零拔插只读模式` switch.
- Offline package: `output/rv1126b-report-gateway-1.2.1.zip` (SHA-256 `d950bfc639360491561ad1e0e3523e8b300b2c12663f3dabab1dc78aa98f4e3d`, `compatibleFrom: ["*"]`, `atomic_release`, preserves `/etc/gadget-msc-printer/*` and `/var/lib/gadget-msc-printer/*`).
- Tests: `tests/test_fat_reader.py` (4 cases), `tests/test_msc_monitor.py` (11 cases), `tests/test_fibx_support.py` (4 cases), `tests/test_release_version.py` (`1.2.1`).

---

## 1. Release `v1.2` (`1.2.0`, Commit `c188348`, 2026-12-04)

### 1.1 Architecture & Runtime Additions
- **Native 4K QR Pipeline (C++)**:
  - Files added: `camera/native/include/qr_detector_rknn.h`, `camera/native/src/qr_detector_rknn.cc`, `camera/native/include/qr_scanner.h`, `camera/native/src/qr_scanner.cc`, `camera/native/src/qr_scan_probe.cc`, `camera/models/qrdet.json`.
  - Files modified: `camera/native/CMakeLists.txt`, `camera/native/include/rga_preprocessor.h`, `camera/native/src/rga_preprocessor.cc`, `camera/native/src/native_pipeline_service.cc`, `camera/models/manifest.json`, `scripts/build_rv1126b_native.sh`, `scripts/install_rv1126b_dependencies.sh`.
  - Flow: Camera YUV/NV12 frame -> brightness-compensated local motion wake -> RKNN INT8 detector (`qrdet-rv1126b-i8.rknn`, `1x3x544x960`, sha256 `998901dcb3f8b7d81c5d55d254e87a7923801e35d67ec58545f223ccf1cb3af6`) + NMS dedup -> RGA crop from 4K frame -> `ZXing-C++` (`libZXing.so.3`) decode -> emits native QR JSON to intake controller.
  - Power & state guards:
    - Sleeps when scene is static; wakes on motion above area threshold; auto-sleeps after static timeout (~1.2s).
    - Per-region bad-code cooldown prevents unresolvable QR codes from starving valid codes on the same sheet.
    - Python controller acknowledges valid query hits back via `camera.env` so native pipeline locks/sleeps immediately; ignores duplicate patient code on re-wake; replaces only on new code; locked during HID typing (`entering`).
- **QR Query Backend (`src/gadget_msc_printer/intake/qr_query.py`, `controller.py`, `web.py`, `config.py`, `screen.py`)**:
  - Supports `source_mode`: `'ocr' | 'qr'` (default `'ocr'`).
  - Query config block in `/etc/gadget-msc-printer/recognition.json` under `qr_api`:
    - `endpoint`, `method` (`GET`/`POST`), `param_name` (supports single or comma-separated fallback e.g. `patientId`, `hisExamNo`, `reportNo`, `patientId,hisExamNo,reportNo`), `item_param_name` (default `itemCodes`), `item_codes`, `hospital_code`, `timeout_seconds` (default `5.0`), `include_barcodes` (default `false`), `url_param`, `code_regex`, `field_mapping`.
  - New HTTP endpoints in `src/gadget_msc_printer/intake/web.py`:
    - `POST /api/recognition/qr-test`: accepts `{ config, code, param_name }` (direct query) or camera frame scan; returns flattened `record_fields` + `field_previews` (including `pinyin_joined`, `pinyin_syllables`).
    - `POST /api/recognition/qr-reset`: resets QR lock/cooldown state.
  - Screen overlay (`src/gadget_msc_printer/intake/screen.py`): bottom-left QR scanning popup rendered only when `source_mode == 'qr'` and native QR scan pipeline is actively running; coexists with bottom-right report upload toast.
- **Gender Branch HID Action (`gender_branch`)**:
  - Schema (`src/gadget_msc_printer/intake/config.py:validate_action`):
    - `type: 'gender_branch'`, `field: <enabled_field_key>`, `male_actions: list[Action]` (0..20), `female_actions: list[Action]` (0..20), optional `delay_after_ms` (`0..60000`).
    - Nested `gender_branch` (directly or inside `condition`) is explicitly rejected (`ValueError`).
    - Allowed sub-action types: `click`, `double_click`, `key`, `hotkey`, `wait` (and standard validated non-nested actions).
  - Execution (`src/gadget_msc_printer/intake/controller.py`):
    - `normalize_gender(value)`: `{'男','男性','m','male','1'} -> 'male'`; `{'女','女性','f','female','2'} -> 'female'`; all other/empty values -> `''` (no-op skip).
    - Executes matching step list sequentially via `execute(step)`; skips outer sleep if `delay_after_ms` is omitted.
- **Web Portal (`portal/portal/src/views/gateway/RecognitionView.vue`, `CoordinatePicker.vue`)**:
  - Dedicated `扫码查询` tab with two bands: `查询接口与测试` (segmented param selector, collapsible `高级接口选项`, direct/camera test bar, filterable 3-column result table) and `录入信息` (aligned `<el-table>` synced with `profile.actions`).
  - `性别分支点击流程` modal for configuring `male_actions` / `female_actions`, with `下拉 2 步模板` and `复用男流程结构` helpers.
  - Auto-creates `gender_branch` and opens modal when adding returned fields matching `sex|gender|patientsex|patient_sex`.
  - `CoordinatePicker.vue`: `<el-dialog append-to-body>` so coordinate picker stacks cleanly above nested modals.
- **MSC Rebind Delay (`src/gadget_msc_printer/config.py`, `msc_monitor.py`, `config.example.yaml`)**:
  - Added `MscConfig.rebind_delay_seconds: float = 5.0` (validated `0..60`).
  - `_wait_before_rebind()` runs in `_extract_cycle_locked()` after `umount`/`losetup -d` and before `_attach_backing_file()`/`_bind_gadget()`.
- **Offline Package Packaging**:
  - Native binaries (`rk3568_native_pipeline_service`, `rv1126b_qr_scan_probe`) linked with `RUNPATH=$ORIGIN` and bundled alongside `camera/bin/libZXing.so.3` (from `libzxing3:arm64 2.2.1-3`).
  - Built artifact: `output/rv1126b-report-gateway-1.2.0.zip` (`288` files, `compatibleFrom: ["*"]`, sha256 `b7c78d1d2b90f79ea5c96f318d7089086faf3ad7b2dc52ff03e0f4d87155cae2`, untracked by `.gitignore`).

### 1.2 Tests Added / Updated
- `tests/test_qr_query.py` (new): QR candidate extraction, multi-param fallback, native JSON intake, wake/ack/sleep/cooldown state machine, `/api/recognition/qr-test` & `/api/recognition/qr-reset`.
- `tests/test_intake.py`: `gender_branch` config validation, nesting rejection, `normalize_gender`, branch execution & unknown skip.
- `tests/test_intake_screen.py`: QR scanning popup visibility & toast coexistence.
- `tests/test_msc_monitor.py`: `rebind_delay_seconds` wait behavior before rebind.
- `tests/test_release_version.py`: asserts `1.2.0`.

---

## 2. Release `v1.1` (`1.1.0`, Commit `e16217b`, 2026-12-03)

### 2.1 Protocol, Backend & UI Changes
- **Report Upload `202` & `205` Semantics (`src/gadget_msc_printer/report_upload.py`, `report_info.py`, `web.py`, `intake/report_activity.py`, `intake/screen.py`)**:
  - `data.code == "202"`:
    - Single candidate & audited (`examState` audited): marks job failed/blocked with explicit audited message; disables auto-retry.
    - Multiple candidates: suspends job in awaiting-selection state storing candidate list; exposes selection in Web UI (`portal/portal/src/views/gateway/ReportsView.vue`) and screen notification.
  - New HTTP route: `POST /api/reports/{job_id}/select-application` -> writes selected `ReportNo` into job's `ReportInfo.xml` and re-uploads to `uploadOriginalReport`; subsequent retry preserves selected `ReportNo`.
  - `data.code == "205"` (no matching exam application): stops auto-retry immediately to prevent duplicate unmatched server tasks.
- **`ReportInfo.xml` `IsDoctorSelect` Support (`src/gadget_msc_printer/config.py`, `report_info.py`, `config.example.yaml`, `ConfigView.vue`)**:
  - Added `DeviceConfig.is_doctor_select: bool = False`.
  - `report_info.py` accepts both legacy 3-tag (`DeviceCode`, `ExamDoct`, `ExamDoctCode`) and 4-tag (`+ IsDoctorSelect`, lowercase `"true"`/`"false"`) XML without namespaces, plus optional `ReportNo` on selection re-upload.
- **Camera Preview Switch (`src/gadget_msc_printer/intake/config.py`, `controller.py`, `web.py`, `CameraPreview.vue`, `RecognitionView.vue`)**:
  - Added `preview_enabled: bool = True` to `recognition.json` (toggling does NOT increment capture rule `schema_revision` and is allowed while busy).
  - When `false`: disconnects WebRTC in frontend, blocks `/api/recognition/preview`, and stops on-board preview streaming service on demand.

### 2.2 Tests Added / Updated
- `tests/test_report_upload.py`: `202` single audited block, `202` multi-candidate suspend + select-application re-upload, retry preserving `ReportNo`, `205` stop-retry.
- `tests/test_report_info.py`: `IsDoctorSelect` validation & legacy 3-tag XML compatibility.
- `tests/test_web.py`, `tests/test_preview.py`, `tests/test_intake.py`, `tests/test_intake_screen.py`: preview switch & select-application APIs.

---

## 3. Release `v1.0` (`1.0.0`, Commit `7c92cd0`, 2026-12-02)

Aggregates commits `b5397ea`, `49ee2db`, `a75fe3b`, `aafc4e8`, `c20df77`, `fe99399`, `7c92cd0` on top of initial import `93e5be5`.

### 3.1 Features & Fixes Included in Baseline
- **Terminal Registration (`src/gadget_msc_printer/terminal_register.py`, `config.py`, `web.py`, `ConfigView.vue`)**:
  - Endpoints: `GET /api/terminal/register`, `POST /api/terminal/register` (calls upstream `saveTerminalConfig` with `hospitalCode` header and ASCII-safe `macCode` header).
  - Allows empty initial `device_code`; extracts server-returned `deviceCode` and syncs back to `/etc/gadget-msc-printer/config.yaml` and `/var/lib/gadget-msc-printer/device/ReportInfo.xml`.
  - Adds `company_update` organization fields (`hospital_id`, `hospital_area_code`, `hospital_area_id`, `dept_code`, `dept_id`) sharing `upload.hospital_code`.
- **Retry XML Refresh (`src/gadget_msc_printer/web.py`, `report_upload.py`)**:
  - `POST /api/reports/{job_id}/retry` refreshes `xml_content` from current `ReportInfo.xml` before re-queueing.
- **FibroScan `.fibx` Native Extraction (`src/gadget_msc_printer/pdf_converter.py`, `msc_monitor.py`, `config.example.yaml`)**:
  - Added `.fibx` to `msc.report_extensions`.
  - Unpacks `.fibx` as ZIP, resolves embedded PDF via `ExamReport.xml` `<ReportLink>` (with fallback to `report.pdf`), and outputs original PDF into `reports_pdf/msc-new/`.
- **Fixed Name Split Derived Fields (`src/gadget_msc_printer/intake/config.py`, `camera/scripts/native_structured_worker.py`, `RecognitionView.vue`)**:
  - `ensure_name_split_fields()` ensures `patient_surname` (`姓`) and `patient_given_name` (`名`) derived fields exist on both default and legacy configs when `patient_name` is enabled.
  - `split_person_name()` handles standard Chinese names, compound surnames (`欧阳`, `司马`, etc.), and space-separated Latin names.
- **MSC Latency Optimization (`src/gadget_msc_printer/msc_monitor.py`, `report_upload.py`, `config.example.yaml`)**:
  - Reduced poll/stable/quiet intervals (`poll_interval_seconds: 1`, `file_stable_seconds: 0.5`, `msc.stable_seconds: 0.5`, `msc.quiet_seconds: 1.0`), cutting end-to-end U-disk capture-to-upload latency from 10–20s to 2–3s.
- **Wi-Fi & Hotspot Reliability (`src/gadget_msc_printer/wifi_manager.py`, `WifiConfigView.vue`)**:
  - Fixed Wi-Fi station connection and AP hotspot switching regressions.

### 3.2 Tests Added / Updated
- `tests/test_terminal_register.py`, `tests/test_fibx_support.py`, `tests/test_wifi_manager.py`, `tests/test_intake.py`, `tests/test_release_version.py`.

---

## 4. Key Invariants for Future Agent Changes
- **No Silent Auto-Retry on Business Rejections**: Never re-enable blind retry for upload responses `202` (audited or awaiting selection) or `205` (unmatched).
- **Preserve User/Board State During Updates**: `ApplicationInstaller.install()` blocks updates if `/run/rv1126b-gateway/status.json` phase is in `('recognizing', 'waiting_entry', 'entering')`.
- **Offline Self-Containment**: Any new `.so` dependency added to `camera/native` binaries MUST either exist in the base RV1126B image or be bundled in `camera/bin/` with `RUNPATH=$ORIGIN` so offline upgrade ZIPs work without `apt`.
- **Action Validation Safety**: `intake/config.py` intentionally disallows `input_literal`, `submit`, `save`, `wait_for_text`, and nested `gender_branch` actions.
- **Untracked Local Artifacts**: `camera/bin/*`, `camera/models/*.rknn`, `third_party/*/bin/*`, `third_party/escapy-arm64-wheelhouse/*.whl`, `portal/portal/dist/`, and `output/*.zip` are gitignored; building a valid company update ZIP via `scripts/build_company_update_zip.py` requires all of them to be present locally.
- **Standard Save / Release Workflow (`保存`)**: Whenever the user asks to save/release a version (`保存 vX.Y.Z`), always complete all four steps together: (1) bump version touchpoints & update both `CHANGELOG.md` and `CHANGELOG.ai.md`, (2) commit locally on `main` and create tag `vX.Y.Z`, (3) push `main` and `vX.Y.Z` to `gitlab` (direct), and (4) push `main` and `vX.Y.Z` to `origin` (GitHub; use `-c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897` if direct `github.com:443` fails while Windows system proxy is active).
