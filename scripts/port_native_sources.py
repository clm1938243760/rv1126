"""One-time source adaptation of the copied, verified RV1126B camera pipeline."""
from pathlib import Path

path = Path(__file__).resolve().parents[1] / 'camera/native/src/native_pipeline_service.cc'
source = path.read_text(encoding='utf-8')


def replace(old, new):
    global source
    assert source.count(old) == 1, old[:100]
    source = source.replace(old, new, 1)


replace('#include <functional>', '#include <functional>\n#include <future>')
replace('key == "OCR_REGION_BOTTOM" || key == "OCR_DOCUMENT_LONG_SIDE"',
        'key == "OCR_REGION_BOTTOM" || key == "OCR_DOCUMENT_LONG_SIDE" ||\n'
        '            key == "OCR_REGION_LEFT" || key == "OCR_REGION_RIGHT" ||\n'
        '            key == "RECOGNITION_ENABLED" || key == "RECOGNITION_MANUAL" ||\n'
        '            key == "MANUAL_TRIGGER" || key == "PAPER_REMOVAL_MS"')
replace('    config.rotation_degrees = EnvironmentInteger(',
        '    config.recognition_left = EnvironmentDouble("OCR_REGION_LEFT", 0.0, 0.0, 0.999999);\n'
        '    config.recognition_right = EnvironmentDouble("OCR_REGION_RIGHT", 1.0, 0.000001, 1.0);\n'
        '    config.rotation_degrees = EnvironmentInteger(')
replace('        Clock::time_point structured_started;', '''        Clock::time_point structured_started;
        std::future<rk3568_camera::OcrResult> pending_ocr;
        std::string pending_capture_id;
        std::function<void(const rk3568_camera::OcrResult&)> finish_ocr;
        int last_manual_trigger = EnvironmentInteger("MANUAL_TRIGGER", 0, 0, 1000000000);
        bool manual_requested = false;''')
replace('        while (g_running.load()) {', '''        while (g_running.load()) {
            ReloadCaptureEnvironment();
            const bool recognition_enabled = EnvironmentInteger("RECOGNITION_ENABLED", 1, 0, 1) != 0;
            const bool manual_mode = EnvironmentInteger("RECOGNITION_MANUAL", 0, 0, 1) != 0;
            tracker.SetRemovalSpan(static_cast<std::uint64_t>(
                EnvironmentInteger("PAPER_REMOVAL_MS", 300, 100, 5000)) * 1000000ULL);
            const int trigger = EnvironmentInteger("MANUAL_TRIGGER", 0, 0, 1000000000);
            if (trigger != last_manual_trigger) {
                manual_requested = recognition_enabled && manual_mode && !pending_ocr.valid() &&
                    tracker.state() != rk3568_camera::PaperState::kLocked;
                last_manual_trigger = trigger;
            }
            if (!recognition_enabled || !manual_mode) manual_requested = false;''')
replace('                    stability = tracker.UpdatePresent(frame.sequence, frame.timestamp_ns, detection);', '''                    if (tracker.state() == rk3568_camera::PaperState::kLocked) {
                        stability = tracker.UpdatePresent(frame.sequence, frame.timestamp_ns, detection);
                    } else if (recognition_enabled && !pending_ocr.valid()) {
                        if (manual_mode) {
                            if (manual_requested) {
                                stability = tracker.LockPresent(frame.sequence, frame.timestamp_ns, detection);
                                manual_requested = false;
                            } else {
                                stability.reason = "manual_ready";
                            }
                        } else {
                            stability = tracker.UpdatePresent(frame.sequence, frame.timestamp_ns, detection);
                        }
                    }''')
replace('                    stability = tracker.UpdateMissing(frame.sequence, frame.timestamp_ns);', '''                    if (manual_requested) {
                        manual_requested = false;
                        active_capture_id = CaptureId(frame.sequence);
                        AtomicWrite(status_path, StagePayload("capture_error", "paper_not_detected",
                            frame.sequence, 0, 0.0, &detection, active_capture_id), 0600);
                        capture.Requeue(frame);
                        requeued = true;
                        continue;
                    }
                    stability = tracker.UpdateMissing(frame.sequence, frame.timestamp_ns);''')
replace('                if (!stability.triggered) {', '''                // OCR runs on its own context while fresh frames keep checking paper removal.
                // Only the capture loop publishes results, and only for the still-active paper.
                if (pending_ocr.valid()) {
                    if (pending_ocr.wait_for(std::chrono::milliseconds(0)) == std::future_status::ready) {
                        try {
                            const auto result = pending_ocr.get();
                            if (!active_capture_id.empty() && active_capture_id == pending_capture_id)
                                finish_ocr(result);
                        } catch (const std::exception&) {
                            if (active_capture_id == pending_capture_id) {
                                terminal_payload = StagePayload("capture_error", "ocr_failed",
                                    frame.sequence, 0, 0.0, &detection, active_capture_id);
                                AtomicWrite(status_path, terminal_payload, 0600);
                                terminal_status_visible = true;
                            }
                        }
                        finish_ocr = {};
                        pending_capture_id.clear();
                    }
                    capture.Requeue(frame);
                    requeued = true;
                    continue;
                }

                if (!stability.triggered) {''')
start = source.index('                AtomicWrite(status_path,\n                            StagePayload("checking_quality"')
end = source.index('                capture_operation = "transform_plan";', start)
source = source[:start] + '''                auto stage_started = Clock::now();
                rk3568_camera::FrameQualityResult quality;
                quality.accepted = true;  // No independent image-quality gate in this product.
                const double quality_ms = 0.0;
                const double stable_ms = manual_mode ? 0.0 : first_present_ns > 0
                    ? (frame.timestamp_ns - first_present_ns) / 1000000.0
                    : stability.stable_span_ns / 1000000.0;

''' + source[end:]
replace('                const rk3568_camera::OcrResult result = ocr.RecognizeRgb(region_rgb);', '''                pending_capture_id = capture_id;
                pending_ocr = std::async(std::launch::async, [&ocr, region_rgb]() {
                    return ocr.RecognizeRgb(region_rgb);
                });
                const cv::Size region_size = region_rgb.size();
                terminal_payload = StagePayload("ocr_running", "recognizing", frame.sequence,
                    stability.observations, 0.0, &detection, capture_id);
                terminal_status_visible = true;
                finish_ocr = [&, capture_id, frame, quality, stable_ms, quality_ms, crop_ms,
                              transform_ms, workflow_started, detection, region_size]
                             (const rk3568_camera::OcrResult& result) {''')
replace('OcrPrivatePayload(capture_id, result, region_rgb.size(),',
        'OcrPrivatePayload(capture_id, result, region_size,')
replace('                capture_operation = "publish_ocr";', '                // Publish only after the active capture-id check above.')
replace('                next_terminal_heartbeat_ns = frame.timestamp_ns + 1000000000ULL;\n            } catch',
        '                next_terminal_heartbeat_ns = frame.timestamp_ns + 1000000000ULL;\n'
        '                };\n            } catch')
path.write_text(source, encoding='utf-8')
print('Adapted native capture: manual trigger, 300 ms removal, asynchronous OCR, free ROI, no quality gate')
