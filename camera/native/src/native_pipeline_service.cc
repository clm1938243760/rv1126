#include "docaligner_rknn.h"
#include "detection_cadence.h"
#include "document_transform.h"
#include "frame_quality.h"
#include "npu_frequency_guard.h"
#include "paper_corner_refiner.h"
#include "paper_detection_orientation.h"
#include "paper_stability.h"
#include "ppocr_engine.h"
#include "rga_preprocessor.h"
#include "v4l2_capture.h"
#include "structured_feedback.h"
#ifdef RV1126B_FEC
#include "fec_document_warp.h"
#endif
#ifdef RV1126B_QR_SCANNER
#include "qr_scanner.h"
#endif

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <functional>
#include <future>
#include <iomanip>
#include <iostream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>

#include <opencv2/imgproc.hpp>
#include <opencv2/imgcodecs.hpp>
#include "jpeg_encode.h"
#ifdef RV1126B_MPP_PREVIEW
#include "mpp_preview_encoder.h"
#endif
#include <fstream>
#include <condition_variable>
#include <mutex>
#include <thread>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#include <time.h>

namespace {

using Clock = std::chrono::steady_clock;

std::atomic<bool> g_running(true);
rk3568_camera::DocumentTransformConfig g_transform_config;
cv::Size g_document_size;
cv::Mat g_recognition_to_frame;
std::string g_capture_schema;
std::string g_warp_backend="cpu";
double g_warp_ms=0.0,g_fec_mesh_ms=0.0,g_fec_hardware_ms=0.0,g_fec_color_ms=0.0;

std::string ReadText(const std::string& path) {
    std::ifstream stream(path);
    if (!stream) throw std::runtime_error("cannot read configuration: " + path);
    return std::string(std::istreambuf_iterator<char>(stream), std::istreambuf_iterator<char>());
}

void ReloadCaptureEnvironment() {
    const char* path = std::getenv("CAMERA_ENV_FILE");
    if (!path || !*path) return;
    std::ifstream stream(path);
    if (!stream) throw std::runtime_error("cannot read camera environment");
    std::string line;
    while (std::getline(stream, line)) {
        const auto equals = line.find('=');
        if (equals == std::string::npos) continue;
        const std::string key = line.substr(0, equals);
        if (key == "OCR_ROTATION" || key == "OCR_REGION_TOP" ||
            key == "OCR_REGION_BOTTOM" || key == "OCR_DOCUMENT_LONG_SIDE" ||
            key == "OCR_REGION_LEFT" || key == "OCR_REGION_RIGHT" ||
            key == "RECOGNITION_ENABLED" || key == "RECOGNITION_MANUAL" ||
            key == "MANUAL_TRIGGER" || key == "PAPER_REMOVAL_MS" || key == "CANCEL_GENERATION" ||
            key == "QR_SCAN_ENABLED" || key == "QR_INCLUDE_BARCODES" ||
            key == "QR_SCAN_ONCE_TRIGGER" || key == "QR_ACCEPTED_WAKE" ||
            key == "QR_FILLING" || key == "QR_STATIC_TIMEOUT_MS") {
            const std::string value = line.substr(equals + 1);
            setenv(key.c_str(), value.c_str(), 1);
        }
    }
}

void HandleSignal(int) { g_running.store(false); }

double ElapsedMs(Clock::time_point started) {
    return std::chrono::duration<double, std::milli>(Clock::now() - started).count();
}

std::uint64_t MonotonicNs() {
    timespec now{};
    clock_gettime(CLOCK_MONOTONIC, &now);
    return static_cast<std::uint64_t>(now.tv_sec) * 1000000000ULL + now.tv_nsec;
}

int EnvironmentInteger(const char* name, int fallback, int minimum, int maximum) {
    const char* value = std::getenv(name);
    if (value == nullptr || *value == '\0') return fallback;
    char* end = nullptr;
    errno = 0;
    const long parsed = std::strtol(value, &end, 10);
    if (errno != 0 || end == value || *end != '\0' || parsed < minimum || parsed > maximum) {
        throw std::invalid_argument(std::string("invalid ") + name);
    }
    return static_cast<int>(parsed);
}

double EnvironmentDouble(const char* name, double fallback,
                         double minimum, double maximum) {
    const char* value = std::getenv(name);
    if (value == nullptr || *value == '\0') return fallback;
    char* end = nullptr;
    errno = 0;
    const double parsed = std::strtod(value, &end);
    if (errno != 0 || end == value || *end != '\0' || !std::isfinite(parsed) ||
        parsed < minimum || parsed > maximum) {
        throw std::invalid_argument(std::string("invalid ") + name);
    }
    return parsed;
}

rk3568_camera::DocumentTransformConfig LoadTransformConfig() {
    rk3568_camera::DocumentTransformConfig config;
    config.canonical_long_side = EnvironmentInteger(
        "OCR_DOCUMENT_LONG_SIDE", config.canonical_long_side, 256, 8192);
    config.recognition_top = EnvironmentDouble(
        "OCR_REGION_TOP", config.recognition_top, 0.0, 0.999999);
    config.recognition_bottom = EnvironmentDouble(
        "OCR_REGION_BOTTOM", config.recognition_bottom, 0.000001, 1.0);
    config.recognition_left = EnvironmentDouble("OCR_REGION_LEFT", 0.0, 0.0, 0.999999);
    config.recognition_right = EnvironmentDouble("OCR_REGION_RIGHT", 1.0, 0.000001, 1.0);
    config.rotation_degrees = EnvironmentInteger(
        "OCR_ROTATION", config.rotation_degrees, 0, 270);
    config.preserve_aspect_ratio = EnvironmentInteger("OCR_PRESERVE_ASPECT", 0, 0, 1) != 0;
    if (config.rotation_degrees % 90 != 0 ||
        config.recognition_top >= config.recognition_bottom) {
        throw std::invalid_argument("invalid document transform configuration");
    }
    return config;
}

cv::Mat RotateDetectorInput(const cv::Mat& input, int clockwise_degrees) {
    if (clockwise_degrees == 0) return input;
    cv::Mat rotated;
    if (clockwise_degrees == 90) {
        cv::rotate(input, rotated, cv::ROTATE_90_CLOCKWISE);
    } else if (clockwise_degrees == 180) {
        cv::rotate(input, rotated, cv::ROTATE_180);
    } else if (clockwise_degrees == 270) {
        cv::rotate(input, rotated, cv::ROTATE_90_COUNTERCLOCKWISE);
    } else {
        throw std::invalid_argument("invalid PAPER_DETECTOR_ROTATION");
    }
    return rotated;
}

void AppendRecognitionConfig(std::ostringstream& output) {
    output << ",\"stable_corner_limit_pixels\":"
           << rk3568_camera::StabilityConfig().maximum_corner_shift_pixels
           << ",\"ocr_rotation\":" << g_transform_config.rotation_degrees
           << ",\"ocr_document_long_side\":" << g_transform_config.canonical_long_side
           << ",\"ocr_document_short_side\":";
    if (!g_document_size.empty()) {
        output << std::min(g_document_size.width, g_document_size.height);
    } else if (g_transform_config.preserve_aspect_ratio) {
        output << "null";
    } else {
        output << g_transform_config.canonical_short_side;
    }
    output << ",\"rectified_document_size\":";
    if (g_document_size.empty()) {
        output << "null";
    } else {
        output << "{\"width\":" << g_document_size.width
               << ",\"height\":" << g_document_size.height << '}';
    }
    output << ",\"ocr_preserve_aspect\":" << (g_transform_config.preserve_aspect_ratio ? "true" : "false")
           << ",\"recognition_region\":{\"enabled\":true,"
           << "\"coordinate_space\":\"rectified_document_normalized\","
           << "\"crop_normalized\":[" << g_transform_config.recognition_left << ',' << g_transform_config.recognition_top
           << ',' << g_transform_config.recognition_right << ',' << g_transform_config.recognition_bottom << ']'
           << ",\"accept_normalized\":[" << g_transform_config.recognition_left << ',' << g_transform_config.recognition_top
           << ',' << g_transform_config.recognition_right << ',' << g_transform_config.recognition_bottom << "]}";
}

std::string JsonEscape(const std::string& value) {
    std::ostringstream output;
    for (unsigned char character : value) {
        switch (character) {
            case '"': output << "\\\""; break;
            case '\\': output << "\\\\"; break;
            case '\b': output << "\\b"; break;
            case '\f': output << "\\f"; break;
            case '\n': output << "\\n"; break;
            case '\r': output << "\\r"; break;
            case '\t': output << "\\t"; break;
            default:
                if (character < 0x20U) {
                    output << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                           << static_cast<int>(character) << std::dec;
                } else {
                    output << static_cast<char>(character);
                }
        }
    }
    return output.str();
}

void AtomicWrite(const std::string& path, const std::string& payload, mode_t mode,
                 bool append_newline = true) {
    const std::string temporary = path + ".tmp." + std::to_string(getpid());
    std::remove(temporary.c_str());
    const int descriptor = open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC,
                                mode);
    if (descriptor < 0) {
        throw std::runtime_error("cannot create " + temporary);
    }
    const std::string content = append_newline ? payload + '\n' : payload;
    std::size_t written = 0;
    while (written < content.size()) {
        const ssize_t count = write(descriptor, content.data() + written,
                                    content.size() - written);
        if (count < 0 && errno == EINTR) {
            continue;
        }
        if (count <= 0) {
            close(descriptor);
            std::remove(temporary.c_str());
            throw std::runtime_error("cannot write " + temporary);
        }
        written += static_cast<std::size_t>(count);
    }
    bool publish_failed = fchmod(descriptor, mode) != 0;
    if (fsync(descriptor) != 0) publish_failed = true;
    if (close(descriptor) != 0) publish_failed = true;
    if (!publish_failed && std::rename(temporary.c_str(), path.c_str()) != 0) {
        publish_failed = true;
    }
    if (publish_failed) {
        std::remove(temporary.c_str());
        throw std::runtime_error("cannot publish " + path);
    }
}

// The capture loop owns the V4L2 buffer. Make an independent full-frame copy;
// JPEG runs on a separate worker and never keeps or requeues camera buffers.
// Only one pending image is retained so a slow encoder cannot build a queue.
class FullResolutionPreview {
public:
    FullResolutionPreview(std::string path, int jpeg_quality, int interval_ms)
        : path_(std::move(path)), jpeg_quality_(jpeg_quality), interval_ms_(interval_ms) {
        if (!path_.empty()) worker_ = std::thread([this] { Run(); });
    }
    ~FullResolutionPreview() {
        { std::lock_guard<std::mutex> lock(mutex_); stopping_ = true; }
        changed_.notify_all();
        if (worker_.joinable()) worker_.join();
    }
    void Offer(const rk3568_camera::Nv12Frame& frame,
               const rk3568_camera::RgaPreprocessor& rga) {
        if (path_.empty() || Clock::now() < next_) return;
        next_ = Clock::now() + std::chrono::milliseconds(interval_ms_);
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (busy_ || !pending_.empty()) return;
        }
        try {
#ifdef RV1126B_MPP_PREVIEW
            cv::Mat image(frame.height * 3 / 2, frame.width, CV_8UC1);
            if (!frame.virtual_address || frame.width != 3840 || frame.height != 2160)
                throw std::runtime_error("unexpected preview input");
            for (int row = 0; row < frame.height; ++row)
                std::memcpy(image.ptr(row), frame.virtual_address + row * frame.width_stride, frame.width);
            const unsigned char* uv = frame.virtual_address + frame.width_stride * frame.height_stride;
            for (int row = 0; row < frame.height / 2; ++row)
                std::memcpy(image.ptr(frame.height + row), uv + row * frame.width_stride, frame.width);
#else
            cv::Mat image = rga.ResizeNv12ToBgr(frame, frame.width, frame.height);
#endif
            { std::lock_guard<std::mutex> lock(mutex_); pending_ = std::move(image); }
            changed_.notify_one();
        } catch (const std::exception&) {
            std::cerr << "4K preview copy failed\n";
        }
    }
private:
    void Run() {
#ifdef RV1126B_MPP_PREVIEW
        std::unique_ptr<MppPreviewEncoder> encoder;
#endif
        while (true) {
            cv::Mat image;
            {
                std::unique_lock<std::mutex> lock(mutex_);
                changed_.wait(lock, [this] { return stopping_ || !pending_.empty(); });
                if (stopping_) return;
                image = std::move(pending_); busy_ = true;
            }
            try {
#ifdef RV1126B_MPP_PREVIEW
                if (!encoder) encoder.reset(new MppPreviewEncoder(3840, 2160, jpeg_quality_));
                const std::string jpeg = encoder->Encode(image.data);
#else
                const std::string jpeg = EncodeCameraJpeg(image, jpeg_quality_);
#endif
                AtomicWrite(path_, jpeg, 0600, false);
            } catch (const std::exception&) {
#ifdef RV1126B_MPP_PREVIEW
                encoder.reset();
#endif
                std::cerr << "4K preview encoding or publication failed\n";
            }
            { std::lock_guard<std::mutex> lock(mutex_); busy_ = false; }
        }
    }
    std::string path_;
    int jpeg_quality_ = 80;
    int interval_ms_ = 500;
    cv::Mat pending_;
    Clock::time_point next_{};
    std::mutex mutex_;
    std::condition_variable changed_;
    bool stopping_ = false;
    bool busy_ = false;
    std::thread worker_;
};

void NotifyStructuredWorker(const std::string& socket_path,
                            const std::string& capture_id) {
    if (socket_path.empty()) return;
    const int descriptor = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (descriptor < 0) return;
    sockaddr_un address;
    std::memset(&address, 0, sizeof(address));
    address.sun_family = AF_UNIX;
    if (socket_path.size() >= sizeof(address.sun_path)) {
        close(descriptor);
        return;
    }
    std::strncpy(address.sun_path, socket_path.c_str(), sizeof(address.sun_path) - 1U);
    sendto(descriptor, capture_id.data(), capture_id.size(), MSG_DONTWAIT,
           reinterpret_cast<const sockaddr*>(&address), sizeof(address));
    close(descriptor);
}

std::string CaptureId(unsigned int sequence) {
    const auto ticks = std::chrono::duration_cast<std::chrono::microseconds>(
                           std::chrono::system_clock::now().time_since_epoch())
                           .count();
    std::ostringstream output;
    output << std::hex << std::setfill('0')
           << std::setw(16) << static_cast<unsigned long long>(ticks)
           << std::setw(8) << sequence
           << std::setw(8) << static_cast<unsigned int>(getpid());
    return output.str();
}

const char* LegacyState(const std::string& stage) {
    if (stage == "waiting_paper" || stage == "stopped") return "absent";
    if (stage == "detecting_stability") return "tracking";
    return "locked";
}

const char* LegacyCaptureStage(const std::string& stage) {
    if (stage == "waiting_paper" || stage == "stopped") return "absent";
    if (stage == "detecting_stability") return "tracking";
    if (stage == "ocr_running") return "ocr_primary";
    if (stage == "structuring") return "structuring";
    if (stage == "structured_complete") return "completed";
    if (stage == "structured_rejected") return "reposition_required";
    if (stage == "capture_error") return "ocr_error";
    if (stage == "quality_rejected") return "burst_rejected";
    if (stage == "ocr_rejected") return "reposition_required";
    if (stage == "ocr_complete") return "completed";
    return "locked";
}

void AppendDetection(std::ostringstream& output,
                     const rk3568_camera::PaperDetection* detection) {
    const bool present = detection != nullptr && detection->detected;
    output << ",\"paper_detected\":" << (present ? "true" : "false")
           << ",\"paper_confidence\":" << (detection ? detection->confidence : 0.0F)
           << ",\"paper_inference_ms\":" << (detection ? detection->inference_ms : 0.0)
           << ",\"frame_size\":{\"width\":"
           << (detection ? detection->frame_width : 3840)
           << ",\"height\":" << (detection ? detection->frame_height : 2160)
           << "},\"paper_corners\":[";
    if (present) {
        for (std::size_t index = 0; index < detection->corners.size(); ++index) {
            if (index > 0) output << ',';
            output << '[' << detection->corners[index].x << ','
                   << detection->corners[index].y << ']';
        }
    }
    output << ']';
}

std::string StagePayload(const std::string& stage, const std::string& reason,
                         unsigned int sequence, int observations,
                         double stage_elapsed_ms = 0.0,
                         const rk3568_camera::PaperDetection* detection = nullptr,
                         const std::string& capture_id = std::string()) {
    std::ostringstream output;
    output << std::fixed << std::setprecision(3);
    output << "{\"ok\":true,\"stage\":\"" << JsonEscape(stage)
           << "\",\"reason\":\"" << JsonEscape(reason)
           << "\",\"sequence\":" << sequence
           << ",\"state\":\"" << LegacyState(stage)
           << "\",\"capture_stage\":\"" << LegacyCaptureStage(stage)
           << "\",\"capture_id\":\"" << JsonEscape(capture_id) << "\""
           << ",\"stable_observations\":" << observations
           << ",\"stable_for\":" << stage_elapsed_ms / 1000.0
           << ",\"stable_target_seconds\":0.180"
           << ",\"burst_target_frames\":1"
           << ",\"stage_elapsed_ms\":" << stage_elapsed_ms
           << ",\"text_only\":true";
    AppendRecognitionConfig(output);
    AppendDetection(output, detection);
    output << ",\"full_text\":{\"available\":false,\"status\":\"waiting\"}"
           << ",\"updated_at_ms\":"
           << std::chrono::duration_cast<std::chrono::milliseconds>(
                  std::chrono::system_clock::now().time_since_epoch()).count()
           << '}';
    return output.str();
}

std::string OcrPrivatePayload(const std::string& capture_id,
                              const rk3568_camera::OcrResult& result,
                              const cv::Size& image_size, double mean_confidence,
                              const rk3568_camera::PaperDetection& detection,
                              double stable_ms, double quality_ms, double crop_ms,
                              double transform_ms, double post_stable_ms) {
    std::ostringstream output;
    output << std::fixed << std::setprecision(4);
    output << "{\"schema_version\":1,\"status\":\"ocr_complete\",\"capture_id\":\""
           << JsonEscape(capture_id) << "\",\"field_schema\":"
           << (g_capture_schema.empty() ? "null" : g_capture_schema)
           << ",\"image_size\":[" << image_size.width << ','
           << image_size.height << "],\"item_count\":" << result.items.size()
           << ",\"mean_confidence\":" << mean_confidence
           << ",\"source\":{\"frame_size\":{\"width\":" << detection.frame_width
           << ",\"height\":" << detection.frame_height << "},\"paper_corners\":[";
    for (std::size_t index = 0; index < detection.corners.size(); ++index) {
        if (index > 0) output << ',';
        output << '[' << detection.corners[index].x << ',' << detection.corners[index].y << ']';
    }
    output << "],\"recognition_mode\":\"fixed_document_region\"";
    AppendRecognitionConfig(output);
    output << ",\"recognition_to_frame\":[";
    if (!g_recognition_to_frame.empty()) {
        for (int row = 0; row < 3; ++row) {
            for (int column = 0; column < 3; ++column) {
                if (row || column) output << ',';
                output << std::setprecision(10) << g_recognition_to_frame.at<double>(row, column);
            }
        }
    }
    output << "]},\"detection_polygons\":[" << std::setprecision(4);
    for (std::size_t index = 0; index < result.detection_polygons.size(); ++index) {
        if (index) output << ',';
        output << '[';
        for (std::size_t point = 0; point < 4; ++point) {
            if (point) output << ',';
            output << '[' << result.detection_polygons[index][point].x << ','
                   << result.detection_polygons[index][point].y << ']';
        }
        output << ']';
    }
    output << "],\"ocr\":[";
    for (std::size_t index = 0; index < result.items.size(); ++index) {
        if (index > 0) output << ',';
        const auto& item = result.items[index];
        int left = image_size.width;
        int top = image_size.height;
        int right = 0;
        int bottom = 0;
        for (const cv::Point& point : item.polygon) {
            left = std::min(left, point.x);
            top = std::min(top, point.y);
            right = std::max(right, point.x);
            bottom = std::max(bottom, point.y);
        }
        output << "{\"text\":\"" << JsonEscape(item.text) << "\",\"score\":"
               << item.score << ",\"box\":[" << left << ',' << top << ',' << right << ','
               << bottom << "],\"polygon\":[";
        for (std::size_t point_index = 0; point_index < item.polygon.size(); ++point_index) {
            if (point_index > 0) output << ',';
            output << '[' << item.polygon[point_index].x << ','
                   << item.polygon[point_index].y << ']';
        }
        output << "],\"recognition_source\":\"primary\"}";
    }
    output << "],\"timings\":{\"stability_ms\":" << stable_ms
           << ",\"quality_ms\":" << quality_ms
           << ",\"crop_ms\":" << crop_ms
           << ",\"transform_ms\":" << transform_ms
           << ",\"warp_ms\":" << g_warp_ms
           << ",\"fec_mesh_ms\":" << g_fec_mesh_ms
           << ",\"fec_hardware_ms\":" << g_fec_hardware_ms
           << ",\"fec_color_ms\":" << g_fec_color_ms
           << ",\"ocr_ms\":" << result.elapsed_ms
           << ",\"ocr_detection_ms\":" << result.detection_ms
           << ",\"ocr_crop_ms\":" << result.crop_ms
           << ",\"ocr_recognition_preprocess_ms\":"
           << result.recognition_preprocess_ms
           << ",\"ocr_recognition_inference_ms\":"
           << result.recognition_inference_ms
           << ",\"ocr_recognition_postprocess_ms\":"
           << result.recognition_postprocess_ms
           << ",\"post_stable_ms\":" << post_stable_ms
           << ",\"paper_to_ocr_ms\":" << stable_ms + post_stable_ms << "}}";
    return output.str();
}

std::string CompletionPayload(const std::string& stage, const std::string& reason,
                              const std::string& capture_id, unsigned int sequence,
                              const rk3568_camera::FrameQualityResult& quality,
                              const rk3568_camera::OcrResult* result,
                              double stable_ms, double quality_ms, double crop_ms,
                              double transform_ms, double end_to_end_ms,
                              double mean_confidence,
                              const rk3568_camera::PaperDetection& detection,
                              const rk3568_camera::StructuredFeedback* feedback = nullptr) {
    std::ostringstream output;
    output << std::fixed << std::setprecision(3);
    output << "{\"ok\":true,\"stage\":\"" << JsonEscape(stage)
           << "\",\"reason\":\"" << JsonEscape(reason)
           << "\",\"capture_id\":\"" << JsonEscape(capture_id)
           << "\",\"sequence\":" << sequence
           << ",\"state\":\"locked\",\"capture_stage\":\""
           << LegacyCaptureStage(stage) << "\",\"stable_for\":" << stable_ms / 1000.0
           << ",\"stable_target_seconds\":0.180,\"burst_target_frames\":1"
           << ",\"text_only\":true";
    AppendRecognitionConfig(output);
    AppendDetection(output, &detection);
    output << ",\"warp_backend\":\"" << g_warp_backend << "\"";
    output << ",\"full_text\":{\"available\":"
           << (result != nullptr && !result->items.empty() ? "true" : "false")
           << ",\"status\":\""
           << (result == nullptr ? "rejected" : result->items.empty() ? "rejected" : "accepted")
           << "\",\"item_count\":" << (result == nullptr ? 0 : result->items.size())
           << ",\"mean_confidence\":" << mean_confidence
           << ",\"elapsed_ms\":" << (result == nullptr ? 0.0 : result->elapsed_ms) << '}'
           << ",\"quality\":{\"accepted\":" << (quality.accepted ? "true" : "false")
           << ",\"sharpness\":" << quality.sharpness
           << ",\"contrast\":" << quality.contrast
           << ",\"glare_ratio\":" << quality.glare_ratio << ",\"reasons\":[";
    for (std::size_t index = 0; index < quality.reasons.size(); ++index) {
        if (index > 0) output << ',';
        output << '\"' << JsonEscape(quality.reasons[index]) << '\"';
    }
    output << "]},\"timings\":{"
           << "\"stability_ms\":" << stable_ms << ",\"quality_ms\":" << quality_ms
           << ",\"crop_ms\":" << crop_ms << ",\"transform_ms\":" << transform_ms
           << ",\"warp_ms\":" << g_warp_ms
           << ",\"fec_mesh_ms\":" << g_fec_mesh_ms
           << ",\"fec_hardware_ms\":" << g_fec_hardware_ms
           << ",\"fec_color_ms\":" << g_fec_color_ms;
    if (result != nullptr) {
        output << ",\"ocr_total_ms\":" << result->elapsed_ms
               << ",\"ocr_detection_ms\":" << result->detection_ms
               << ",\"ocr_crop_ms\":" << result->crop_ms
               << ",\"ocr_recognition_preprocess_ms\":"
               << result->recognition_preprocess_ms
               << ",\"ocr_recognition_inference_ms\":"
               << result->recognition_inference_ms
               << ",\"ocr_recognition_postprocess_ms\":"
               << result->recognition_postprocess_ms;
    }
    if (feedback != nullptr) {
        output << ",\"structured_ms\":" << feedback->structured_ms;
    }
    output << ",\"post_stable_ms\":" << end_to_end_ms
           << ",\"paper_to_ocr_ms\":" << stable_ms + end_to_end_ms
           << ",\"end_to_end_ms\":" << stable_ms + end_to_end_ms +
                (feedback == nullptr ? 0.0 : feedback->structured_ms)
           << "},\"structured\":{\"status\":\""
           << (feedback == nullptr ? "pending" : feedback->status)
           << "\",\"field_count\":" << (feedback == nullptr ? 0 : feedback->field_count)
           << "},\"ocr\":{"
           << "\"item_count\":" << (result == nullptr ? 0 : result->items.size())
           << ",\"recognition_count\":"
           << (result == nullptr ? 0 : result->recognition_count)
           << ",\"mean_confidence\":" << mean_confidence
           << "},\"privacy\":{\"ocr_text_emitted\":false,\"image_saved\":false}}";
    return output.str();
}

std::string DirName(const std::string& path) {
    const auto slash = path.find_last_of('/');
    return slash == std::string::npos ? std::string(".") : path.substr(0, slash);
}

#ifdef RV1126B_QR_SCANNER
class QrMotionDetector {
public:
    static constexpr int kGridW = 64;
    static constexpr int kGridH = 36;
    static constexpr int kCells = kGridW * kGridH;

    explicit QrMotionDetector(int interval_ms = 120,
                              int pixel_diff_threshold = 16,
                              float area_ratio_threshold = 0.025F)
        : interval_ns_(static_cast<std::uint64_t>(interval_ms) * 1000000ULL),
          pixel_diff_threshold_(pixel_diff_threshold),
          changed_cells_threshold_(std::max(1, static_cast<int>(std::round(kCells * area_ratio_threshold)))) {}

    void Reset() {
        has_prev_ = false;
        last_check_ns_ = 0;
        last_ratio_ = 0.0F;
    }

    // Returns true if a new motion check was performed; sets motion_detected accordingly.
    bool Check(const rk3568_camera::Nv12Frame& frame, std::uint64_t now_ns, bool* motion_detected) {
        *motion_detected = false;
        if (!frame.valid || frame.virtual_address == nullptr || frame.width < kGridW || frame.height < kGridH) {
            return false;
        }
        if (last_check_ns_ != 0 && now_ns - last_check_ns_ < interval_ns_) {
            return false;
        }
        last_check_ns_ = now_ns;
        const int stride = frame.width_stride > 0 ? frame.width_stride : frame.width;
        const unsigned char* y_plane = frame.virtual_address;

        int sum = 0;
        for (int gy = 0; gy < kGridH; ++gy) {
            const int cy = (gy * frame.height) / kGridH + (frame.height / (2 * kGridH));
            const int y0 = std::max(0, std::min(frame.height - 7, cy - 3));
            const unsigned char* r0 = y_plane + static_cast<std::size_t>(y0) * stride;
            const unsigned char* r1 = y_plane + static_cast<std::size_t>(y0 + 2) * stride;
            const unsigned char* r2 = y_plane + static_cast<std::size_t>(y0 + 4) * stride;
            const unsigned char* r3 = y_plane + static_cast<std::size_t>(y0 + 6) * stride;
            for (int gx = 0; gx < kGridW; ++gx) {
                const int cx = (gx * frame.width) / kGridW + (frame.width / (2 * kGridW));
                const int x0 = std::max(0, std::min(frame.width - 7, cx - 3));
                // 4x4 strided-by-2 spatial average over an 8x8 patch suppresses raw 4K NV12 sensor noise.
                const int patch =
                    static_cast<int>(r0[x0]) + r0[x0 + 2] + r0[x0 + 4] + r0[x0 + 6] +
                    static_cast<int>(r1[x0]) + r1[x0 + 2] + r1[x0 + 4] + r1[x0 + 6] +
                    static_cast<int>(r2[x0]) + r2[x0 + 2] + r2[x0 + 4] + r2[x0 + 6] +
                    static_cast<int>(r3[x0]) + r3[x0 + 2] + r3[x0 + 4] + r3[x0 + 6];
                const int val = (patch + 8) >> 4;
                cur_[gy * kGridW + gx] = val;
                sum += val;
            }
        }
        const int mean = sum / kCells;
        for (int i = 0; i < kCells; ++i) {
            cur_[i] -= mean;  // Zero-mean luminance to reject global brightness / AE drift.
        }

        if (!has_prev_) {
            std::memcpy(prev_, cur_, sizeof(cur_));
            has_prev_ = true;
            last_ratio_ = 0.0F;
            return true;
        }

        int changed = 0;
        for (int i = 0; i < kCells; ++i) {
            if (std::abs(cur_[i] - prev_[i]) > pixel_diff_threshold_) {
                ++changed;
            }
        }
        std::memcpy(prev_, cur_, sizeof(cur_));
        last_ratio_ = static_cast<float>(changed) / static_cast<float>(kCells);
        *motion_detected = (changed >= changed_cells_threshold_);
        return true;
    }

    float last_ratio() const { return last_ratio_; }

private:
    std::uint64_t interval_ns_ = 120000000ULL;
    int pixel_diff_threshold_ = 16;
    int changed_cells_threshold_ = 58;
    std::uint64_t last_check_ns_ = 0;
    bool has_prev_ = false;
    float last_ratio_ = 0.0F;
    int cur_[kCells] = {};
    int prev_[kCells] = {};
};

std::string QrPayload(const rk3568_camera::QrScanResult& scan,
                      unsigned int sequence,
                      int trigger,
                      int wake_id,
                      bool awake,
                      int frame_width,
                      int frame_height,
                      bool include_barcodes) {
    std::ostringstream output;
    output << std::fixed << std::setprecision(3);
    const auto now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    output << "{\"ok\":true,\"engine\":\"rknn_zxing\",\"sequence\":" << sequence
           << ",\"trigger\":" << trigger
           << ",\"wake_id\":" << wake_id
           << ",\"awake\":" << (awake ? "true" : "false")
           << ",\"timestamp_ms\":" << now_ms
           << ",\"include_barcodes\":" << (include_barcodes ? "true" : "false")
           << ",\"frame_size\":{\"width\":" << frame_width << ",\"height\":" << frame_height << "}"
           << ",\"boxes\":[";
    for (std::size_t i = 0; i < scan.boxes.size(); ++i) {
        if (i > 0) output << ',';
        const auto& b = scan.boxes[i];
        output << "{\"x1\":" << b.x1 << ",\"y1\":" << b.y1
               << ",\"x2\":" << b.x2 << ",\"y2\":" << b.y2
               << ",\"score\":" << b.score << '}';
    }
    output << "],\"codes\":[";
    for (std::size_t i = 0; i < scan.codes.size(); ++i) {
        if (i > 0) output << ',';
        const auto& c = scan.codes[i];
        output << "{\"type\":\"" << JsonEscape(c.type)
               << "\",\"text\":\"" << JsonEscape(c.text)
               << "\",\"score\":" << c.det_score
               << ",\"source\":\"" << JsonEscape(c.source)
               << "\",\"polygon\":[";
        for (std::size_t j = 0; j < c.polygon.size(); ++j) {
            if (j > 0) output << ',';
            output << '[' << c.polygon[j].x << ',' << c.polygon[j].y << ']';
        }
        output << "]}";
    }
    output << "],\"timings\":{\"rga_ms\":" << scan.rga_ms
           << ",\"npu_ms\":" << scan.npu_ms
           << ",\"decode_ms\":" << scan.decode_ms
           << ",\"total_ms\":" << scan.total_ms << "}}";
    return output.str();
}
#endif

}  // namespace

int main(int argc, char** argv) {
    if (argc < 4 || argc > 8) {
        std::cerr << "usage: " << argv[0]
                  << " DOCALIGNER.rknn DET.rknn REC.rknn [DEVICE] [STATUS_JSON] [OCR_JSON] [STRUCTURED_SOCKET]\n";
        return 2;
    }
    const std::string device = argc >= 5 ? argv[4] : "/dev/video0";
    const std::string status_path = argc >= 6
                                        ? argv[5]
                                        : "/run/rk3568-camera/native-status.json";
    const std::string ocr_path = argc >= 7
                                     ? argv[6]
                                     : "/run/rk3568-camera/native-ocr.json";
    const std::string structured_socket =
        argc >= 8 ? argv[7] : "/run/rk3568-camera/structured.sock";
    std::signal(SIGINT, HandleSignal);
    std::signal(SIGTERM, HandleSignal);

    try {
        ReloadCaptureEnvironment();
        g_transform_config = LoadTransformConfig();
        const int npu_minimum_hz = EnvironmentInteger("NPU_MIN_FREQUENCY_HZ", 0, 0, 2000000000);
        const int detector_rotation = EnvironmentInteger(
            "PAPER_DETECTOR_ROTATION", 90, 0, 270);
        if (detector_rotation % 90 != 0) {
            throw std::invalid_argument("PAPER_DETECTOR_ROTATION must be 0, 90, 180, or 270");
        }
        const bool paper_refine_enabled = EnvironmentInteger("PAPER_REFINE_ENABLED", 1, 0, 1) != 0;
        const int paper_refine_tta_modes = EnvironmentInteger(
            "PAPER_REFINE_TTA_MODES", 4, 0, 4);
        rk3568_camera::DocAlignerRknn detector(
            argv[1], 0.5F, rk3568_camera::DocAlignerInputMode::kUint8);
        rk3568_camera::PpOcrEngine ocr(argv[2], argv[3]);
        rk3568_camera::RgaPreprocessor rga;
#ifdef RV1126B_QR_SCANNER
        const char* qr_model_env = std::getenv("QR_DET_MODEL");
        std::string qr_model_path;
        if (qr_model_env && *qr_model_env) {
            qr_model_path = std::string(qr_model_env);
        } else {
            const std::string i8_path = DirName(argv[1]) + "/qrdet-rv1126b-i8.rknn";
            const std::string fp16_path = DirName(argv[1]) + "/qrdet-rv1126b-fp16.rknn";
            qr_model_path = std::ifstream(i8_path).good() ? i8_path : fp16_path;
        }
        const char* native_qr_env = std::getenv("NATIVE_QR_FILE");
        const std::string native_qr_path =
            (native_qr_env && *native_qr_env)
                ? std::string(native_qr_env)
                : (DirName(status_path) + "/native-qr.json");
        const int qr_scan_interval_ms = EnvironmentInteger("QR_SCAN_INTERVAL_MS", 80, 20, 2000);
        std::unique_ptr<rk3568_camera::QrScanner> qr_scanner;
        bool qr_scanner_attempted = false;
        QrMotionDetector qr_motion(120, 16, 0.025F);
        bool qr_was_enabled = false;
        bool qr_motion_awake = false;
        bool last_qr_live_awake = false;
        int qr_wake_id = 0;
        std::uint64_t qr_last_motion_ns = 0;
        std::uint64_t qr_rearm_after_ns = 0;
        std::uint64_t last_qr_scan_ns = 0;
        std::uint64_t last_qr_live_ns = 0;
        unsigned int qr_scan_rounds = 0;
        int last_qr_once_trigger = EnvironmentInteger("QR_SCAN_ONCE_TRIGGER", 0, 0, 1000000000);
#endif
#ifdef RV1126B_FEC
        std::unique_ptr<rk3568_camera::FecDocumentWarp> fec_warp;
        const char* warp_backend=std::getenv("DOCUMENT_WARP_BACKEND");
        if(warp_backend && std::string(warp_backend)=="fec"){
            try{fec_warp.reset(new rk3568_camera::FecDocumentWarp());}
            catch(const std::exception&){std::cerr<<"FEC unavailable; using CPU warp\n";}
        }
#endif
        const char* preview_path = std::getenv("FULL_PREVIEW_FILE");
        const int preview_quality = EnvironmentInteger("PREVIEW_JPEG_QUALITY", 95, 30, 95);
        const int preview_interval = EnvironmentInteger("PREVIEW_INTERVAL_MS", 125, 100, 10000);
        FullResolutionPreview preview(preview_path ? preview_path : "", preview_quality,
                                      preview_interval);
        rk3568_camera::V4l2Nv12Capture capture(device, 3840, 2160, 4);
        rk3568_camera::PaperStabilityTracker tracker;
        rk3568_camera::DetectionCadence cadence;
        rk3568_camera::StructuredFeedbackReceiver feedback_receiver(structured_socket + ".result");
        std::unique_ptr<rk3568_camera::NpuFrequencyGuard> frequency_guard;
        std::uint64_t first_present_ns = 0;
        bool first_present_recorded = false;
        bool terminal_status_visible = false;
        std::string active_capture_id;
        std::string terminal_payload;
        std::uint64_t next_terminal_heartbeat_ns = 0;
        std::function<std::string(const rk3568_camera::StructuredFeedback&)> finish_structured;
        Clock::time_point structured_started;
        std::future<rk3568_camera::OcrResult> pending_ocr;
        std::string pending_capture_id;
        std::function<void(const rk3568_camera::OcrResult&)> finish_ocr;
        bool has_locked_refined_detection = false;
        rk3568_camera::PaperDetection locked_refined_detection;
        int last_manual_trigger = EnvironmentInteger("MANUAL_TRIGGER", 0, 0, 1000000000);
        int last_cancel_generation = EnvironmentInteger("CANCEL_GENERATION", 0, 0, 1000000000);
        bool manual_requested = false;

        AtomicWrite(status_path, StagePayload("waiting_paper", "service_started", 0, 0), 0644);
        while (g_running.load()) {
            ReloadCaptureEnvironment();
            const bool recognition_enabled = EnvironmentInteger("RECOGNITION_ENABLED", 1, 0, 1) != 0;
            const bool manual_mode = EnvironmentInteger("RECOGNITION_MANUAL", 0, 0, 1) != 0;
#ifdef RV1126B_QR_SCANNER
            const bool qr_scan_enabled = EnvironmentInteger("QR_SCAN_ENABLED", 0, 0, 1) != 0;
            const bool qr_filling = EnvironmentInteger("QR_FILLING", 0, 0, 1) != 0;
            const bool qr_include_barcodes = EnvironmentInteger("QR_INCLUDE_BARCODES", 0, 0, 1) != 0;
            const int qr_once_trigger = EnvironmentInteger("QR_SCAN_ONCE_TRIGGER", 0, 0, 1000000000);
            const int qr_accepted_wake = EnvironmentInteger("QR_ACCEPTED_WAKE", 0, 0, 1000000000);
            const int qr_static_timeout_ms = EnvironmentInteger("QR_STATIC_TIMEOUT_MS", 1200, 300, 10000);
            const bool qr_once_requested = qr_once_trigger != last_qr_once_trigger;
            if (qr_scan_enabled && !qr_was_enabled) {
                qr_motion_awake = false;
                qr_motion.Reset();
                qr_last_motion_ns = 0;
                qr_rearm_after_ns = 0;
                if (qr_scanner) qr_scanner->ResetCooldowns();
            } else if (!qr_scan_enabled && qr_was_enabled) {
                qr_motion_awake = false;
                qr_motion.Reset();
                qr_rearm_after_ns = 0;
            }
            qr_was_enabled = qr_scan_enabled;
#endif
            const int cancel_generation = EnvironmentInteger("CANCEL_GENERATION", 0, 0, 1000000000);
            if (cancel_generation != last_cancel_generation) {
                // A cancelled RKNN call may finish, but its capture id can no longer publish a result.
                last_cancel_generation = cancel_generation;
                tracker.Reset();
                active_capture_id.clear();
                finish_structured = {};
                terminal_payload.clear();
                terminal_status_visible = false;
                has_locked_refined_detection = false;
                manual_requested = false;
                first_present_recorded = false;
                first_present_ns = 0;
                g_document_size = cv::Size();
                AtomicWrite(status_path, StagePayload("waiting_paper", "round_cancelled", 0, 0), 0600);
            }
            tracker.SetRemovalSpan(static_cast<std::uint64_t>(
                EnvironmentInteger("PAPER_REMOVAL_MS", 300, 100, 5000)) * 1000000ULL);
            const int trigger = EnvironmentInteger("MANUAL_TRIGGER", 0, 0, 1000000000);
            if (trigger != last_manual_trigger) {
                manual_requested = recognition_enabled && manual_mode &&
                    tracker.state() != rk3568_camera::PaperState::kLocked;
                last_manual_trigger = trigger;
            }
            if (!recognition_enabled || !manual_mode) manual_requested = false;
            rk3568_camera::Nv12Frame frame;
            if (!capture.DequeueLatest(&frame, 1000)) {
                continue;
            }
            bool requeued = false;
            bool processing_capture = false;
            std::string capture_operation;
            rk3568_camera::PaperDetection detection;
            try {
                if (finish_structured) {
                    rk3568_camera::StructuredFeedback feedback;
                    bool ready = feedback_receiver.Receive(active_capture_id, &feedback);
                    if (!ready && ElapsedMs(structured_started) > 5000.0) {
                        feedback.capture_id = active_capture_id;
                        feedback.status = "error";
                        ready = true;
                    }
                    if (ready) {
                        terminal_payload = finish_structured(feedback);
                        finish_structured = {};
                        AtomicWrite(status_path, terminal_payload, 0644);
                    }
                }
                const std::uint64_t now_ns = MonotonicNs();
                const bool stale_frame = frame.monotonic_timestamp && now_ns > frame.timestamp_ns &&
                                         now_ns - frame.timestamp_ns > 200000000ULL;
                if (frame.valid && !stale_frame) preview.Offer(frame, rga);
#ifdef RV1126B_QR_SCANNER
                if (frame.valid && !stale_frame && (qr_scan_enabled || qr_filling || qr_once_requested)) {
                    if (qr_filling && !qr_once_requested) {
                        const bool qr_state_changed = last_qr_live_awake;
                        qr_motion_awake = false;
                        qr_motion.Reset();
                        const char* live_detection_path = std::getenv("LIVE_DETECTION_FILE");
                        if (live_detection_path && *live_detection_path &&
                            (qr_state_changed || last_qr_live_ns == 0 || now_ns - last_qr_live_ns >= 250000000ULL)) {
                            rk3568_camera::PaperDetection qr_live;
                            qr_live.frame_width = frame.width;
                            qr_live.frame_height = frame.height;
                            qr_live.detected = false;
                            AtomicWrite(live_detection_path,
                                StagePayload("detecting", "qr_mode_sleep", frame.sequence, 0,
                                             0.0, &qr_live, active_capture_id), 0600, false);
                            last_qr_live_ns = now_ns;
                            last_qr_live_awake = false;
                        }
                        capture.Requeue(frame);
                        requeued = true;
                        continue;
                    }
                    if (qr_scan_enabled) {
                        if (qr_motion_awake && qr_wake_id > 0 && qr_accepted_wake == qr_wake_id) {
                            // Immediately lock into sleep as soon as Python confirms accepted/same-code.
                            qr_motion_awake = false;
                            qr_rearm_after_ns = now_ns + 500000000ULL;
                            qr_motion.Reset();
                            std::cerr << "QR sleep (accepted wake=" << qr_wake_id << ")\n";
                        }
                        bool motion_now = false;
                        if (qr_motion.Check(frame, now_ns, &motion_now)) {
                            if (!qr_motion_awake) {
                                if (motion_now && now_ns >= qr_rearm_after_ns) {
                                    qr_motion_awake = true;
                                    ++qr_wake_id;
                                    qr_last_motion_ns = now_ns;
                                    last_qr_scan_ns = 0;
                                    if (qr_scanner) qr_scanner->ResetCooldowns();
                                    std::cerr << "QR wake #" << qr_wake_id
                                              << " (motion_ratio=" << qr_motion.last_ratio() << ")\n";
                                }
                            } else {
                                if (motion_now) {
                                    qr_last_motion_ns = now_ns;
                                    if (qr_scanner) qr_scanner->ResetCooldowns();
                                } else {
                                    const std::uint64_t static_ms =
                                        now_ns > qr_last_motion_ns ? (now_ns - qr_last_motion_ns) / 1000000ULL : 0ULL;
                                    const bool static_timed_out =
                                        static_ms >= static_cast<std::uint64_t>(qr_static_timeout_ms);
                                    if (static_timed_out) {
                                        qr_motion_awake = false;
                                        std::cerr << "QR sleep (static_timeout=" << static_ms
                                                  << "ms wake=" << qr_wake_id
                                                  << " ratio=" << qr_motion.last_ratio() << ")\n";
                                    }
                                }
                            }
                        }
                    }
                    const bool need_scan_now = qr_once_requested || qr_motion_awake;
                    if (need_scan_now && !qr_scanner_attempted) {
                        qr_scanner_attempted = true;
                        if (access(qr_model_path.c_str(), R_OK) == 0) {
                            try {
                                qr_scanner.reset(new rk3568_camera::QrScanner(qr_model_path));
                                std::cerr << "QR RKNN+ZXing scanner loaded: " << qr_model_path << "\n";
                            } catch (const std::exception& exc) {
                                std::cerr << "QR RKNN+ZXing scanner unavailable: " << exc.what() << "\n";
                            }
                        }
                    }
                    const char* live_detection_path = std::getenv("LIVE_DETECTION_FILE");
                    const bool qr_live_state_changed = (qr_motion_awake != last_qr_live_awake);
                    if (qr_scan_enabled && live_detection_path && *live_detection_path &&
                        (qr_live_state_changed || last_qr_live_ns == 0 || now_ns - last_qr_live_ns >= 250000000ULL)) {
                        rk3568_camera::PaperDetection qr_live;
                        qr_live.frame_width = frame.width;
                        qr_live.frame_height = frame.height;
                        qr_live.detected = false;
                        AtomicWrite(live_detection_path,
                            StagePayload("detecting", qr_motion_awake ? "qr_mode_live" : "qr_mode_sleep",
                                         frame.sequence, 0,
                                         0.0, &qr_live, active_capture_id), 0600, false);
                        last_qr_live_ns = now_ns;
                        last_qr_live_awake = qr_motion_awake;
                    }
                    const bool interval_due =
                        last_qr_scan_ns == 0 ||
                        now_ns - last_qr_scan_ns >= static_cast<std::uint64_t>(qr_scan_interval_ms) * 1000000ULL;
                    if (qr_scanner && (qr_once_requested || (qr_motion_awake && interval_due))) {
                        ++qr_scan_rounds;
                        const bool allow_full_fallback = qr_once_requested || (qr_scan_rounds % 5 == 0);
                        // Only accumulate/enforce bad-box cooldown after the scene has settled
                        // (>= 300ms after last motion) so motion blur during slip placement never
                        // bans a real small QR for the rest of the 1.2s scan window.
                        const std::uint64_t settle_ms =
                            now_ns > qr_last_motion_ns ? (now_ns - qr_last_motion_ns) / 1000000ULL : 0ULL;
                        const bool use_cooldown = !qr_once_requested && qr_motion_awake && settle_ms >= 300ULL;
                        const auto scan = qr_scanner->ScanNv12(
                            frame, rga, qr_include_barcodes, allow_full_fallback, use_cooldown);
                        AtomicWrite(
                            native_qr_path,
                            QrPayload(scan, frame.sequence, qr_once_trigger, qr_wake_id, qr_motion_awake,
                                      frame.width, frame.height, qr_include_barcodes),
                            0600, false);
                        last_qr_scan_ns = now_ns;
                        if (qr_once_requested) last_qr_once_trigger = qr_once_trigger;
                    } else if (qr_once_requested) {
                        last_qr_once_trigger = qr_once_trigger;
                    }
                    if (qr_scan_enabled) {
                        capture.Requeue(frame);
                        requeued = true;
                        continue;
                    }
                }
#endif
                if (!frame.valid || stale_frame || !cadence.Due(frame.timestamp_ns)) {
                    capture.Requeue(frame);
                    requeued = true;
                    continue;
                }
                cv::Mat detector_input = rga.ResizeNv12ToBgr(frame, 256, 256);
                detector_input = RotateDetectorInput(detector_input, detector_rotation);
                const bool swaps_axes = detector_rotation == 90 || detector_rotation == 270;
                detection = detector.DetectBgr(
                    detector_input, swaps_axes ? frame.height : frame.width,
                    swaps_axes ? frame.width : frame.height);
                detection = rk3568_camera::RemapDetectionFromClockwiseRotation(
                    detection, frame.width, frame.height, detector_rotation);
                const char* live_detection_path = std::getenv("LIVE_DETECTION_FILE");
                if (live_detection_path && *live_detection_path) {
                    const rk3568_camera::PaperDetection& published_live =
                        (tracker.state() == rk3568_camera::PaperState::kLocked &&
                         detection.detected && has_locked_refined_detection)
                            ? locked_refined_detection
                            : detection;
                    AtomicWrite(live_detection_path,
                        StagePayload("detecting", "live_detection", frame.sequence, 0,
                                     0.0, &published_live, active_capture_id), 0600, false);
                }
                rk3568_camera::StabilityUpdate stability;
                if (detection.detected) {
                    if (tracker.state() == rk3568_camera::PaperState::kLocked) {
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
                    }
                    if (!first_present_recorded) {
                        first_present_ns = frame.timestamp_ns;
                        first_present_recorded = true;
                    }
                    if (npu_minimum_hz > 0 && !frequency_guard &&
                        tracker.state() != rk3568_camera::PaperState::kLocked) {
                        const char* sysfs = std::getenv("NPU_DEVFREQ_PATH");
                        frequency_guard.reset(new rk3568_camera::NpuFrequencyGuard(
                            static_cast<unsigned long>(npu_minimum_hz),
                            sysfs ? sysfs : "/sys/class/devfreq/fde40000.npu"));
                    }
                } else {
                    if (manual_requested) {
                        manual_requested = false;
                        active_capture_id = CaptureId(frame.sequence);
                        AtomicWrite(status_path, StagePayload("capture_error", "paper_not_detected",
                            frame.sequence, 0, 0.0, &detection, active_capture_id), 0600);
                        capture.Requeue(frame);
                        requeued = true;
                        continue;
                    }
                    stability = tracker.UpdateMissing(frame.sequence, frame.timestamp_ns);
                    if (tracker.state() == rk3568_camera::PaperState::kAbsent) {
                        frequency_guard.reset();
                        first_present_recorded = false;
                        first_present_ns = 0;
                        terminal_status_visible = false;
                        has_locked_refined_detection = false;
                        active_capture_id.clear();
                        g_document_size = cv::Size();
                        terminal_payload.clear();
                        next_terminal_heartbeat_ns = 0;
                        finish_structured = {};
                    }
                }
                cadence.AfterDetection(frame.timestamp_ns,
                    tracker.state() != rk3568_camera::PaperState::kAbsent);

                // OCR runs on its own context while fresh frames keep checking paper removal.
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

                if (!stability.triggered) {
                    if (terminal_status_visible &&
                        tracker.state() == rk3568_camera::PaperState::kLocked) {
                        if (!terminal_payload.empty() &&
                            frame.timestamp_ns >= next_terminal_heartbeat_ns) {
                            AtomicWrite(status_path, terminal_payload, 0644);
                            next_terminal_heartbeat_ns = frame.timestamp_ns + 1000000000ULL;
                        }
                        capture.Requeue(frame);
                        requeued = true;
                        continue;
                    }
                    const std::string stage =
                        tracker.state() == rk3568_camera::PaperState::kAbsent
                            ? "waiting_paper"
                            : tracker.state() == rk3568_camera::PaperState::kLocked
                                  ? "waiting_removal"
                                  : "detecting_stability";
                    AtomicWrite(status_path,
                                StagePayload(stage, stability.reason, frame.sequence,
                                             stability.observations,
                                             stability.stable_span_ns / 1000000.0,
                                             &detection,
                                             active_capture_id),
                                0644);
                    capture.Requeue(frame);
                    requeued = true;
                    continue;
                }

                const std::string capture_id = CaptureId(frame.sequence);
                active_capture_id = capture_id;
                processing_capture = true;
                g_warp_backend="cpu";
                g_warp_ms=g_fec_mesh_ms=g_fec_hardware_ms=g_fec_color_ms=0.0;
                ReloadCaptureEnvironment();
                g_transform_config = LoadTransformConfig();
                g_document_size = cv::Size();
                const char* schema_path = std::getenv("FIELD_RULES_FILE");
                g_capture_schema = schema_path && *schema_path ? ReadText(schema_path) : "";
                const auto workflow_started = Clock::now();
                auto stage_started = Clock::now();
                rk3568_camera::FrameQualityResult quality;
                quality.accepted = true;  // No independent image-quality gate in this product.
                const double quality_ms = 0.0;
                const double stable_ms = manual_mode ? 0.0 : first_present_ns > 0
                    ? (frame.timestamp_ns - first_present_ns) / 1000000.0
                    : stability.stable_span_ns / 1000000.0;

                if (tracker.has_corner_history()) {
                    const auto median_corners = tracker.MedianCorners();
                    if (rk3568_camera::AcceptRefinedQuad(detection, median_corners)) {
                        detection.corners = median_corners;
                    }
                }
                if (paper_refine_enabled && paper_refine_tta_modes > 0) {
                    capture_operation = "corner_refinement";
                    try {
                        rk3568_camera::PaperRefinementConfig refine_config;
                        refine_config.tta_modes = paper_refine_tta_modes;
                        const cv::Rect refine_crop = rk3568_camera::BuildCoarseToFineCrop(
                            detection, refine_config.margin_ratio);
                        const cv::Mat refine_base = rga.CropResizeNv12ToBgr(
                            frame, refine_crop, 256, 256);
                        const std::vector<int> tta_rotations =
                            rk3568_camera::BuildTtaRotations(
                                detector_rotation, refine_config.tta_modes);
                        std::vector<rk3568_camera::PaperDetection> candidates;
                        candidates.reserve(tta_rotations.size());
                        for (int rotation : tta_rotations) {
                            cv::Mat rotated_input = RotateDetectorInput(refine_base, rotation);
                            const bool tta_swaps = rotation == 90 || rotation == 270;
                            rk3568_camera::PaperDetection cand = detector.DetectBgr(
                                rotated_input,
                                tta_swaps ? refine_crop.height : refine_crop.width,
                                tta_swaps ? refine_crop.width : refine_crop.height);
                            cand = rk3568_camera::RemapDetectionFromClockwiseRotation(
                                cand, refine_crop.width, refine_crop.height, rotation);
                            cand = rk3568_camera::MapCropDetectionToFrame(
                                cand, refine_crop, frame.width, frame.height);
                            candidates.push_back(cand);
                        }
                        detection = rk3568_camera::FuseRefinedCandidates(
                            detection, candidates, refine_config);
                    } catch (const std::exception& exc) {
                        std::cerr << "corner refinement failed; keeping coarse corners: "
                                  << exc.what() << "\n";
                    }
                }
                locked_refined_detection = detection;
                has_locked_refined_detection = true;
                if (live_detection_path && *live_detection_path) {
                    AtomicWrite(live_detection_path,
                        StagePayload("detecting", "live_detection", frame.sequence, 0,
                                     0.0, &locked_refined_detection, active_capture_id),
                        0600, false);
                }

                capture_operation = "transform_plan";
                const rk3568_camera::DocumentTransformPlan transform =
                    rk3568_camera::BuildDocumentTransform(detection, g_transform_config);
                g_document_size = transform.canonical_size;
                cv::Mat offset = cv::Mat::eye(3, 3, CV_64F);
                offset.at<double>(0, 2) = transform.source_bounds.x;
                offset.at<double>(1, 2) = transform.source_bounds.y;
                g_recognition_to_frame = offset * transform.homography.inv();
                stage_started = Clock::now();
                capture_operation = "document_warp";
                cv::Mat region_bgr;
                g_warp_backend="cpu";
                g_warp_ms=g_fec_mesh_ms=g_fec_hardware_ms=g_fec_color_ms=0.0;
#ifdef RV1126B_FEC
                if(fec_warp){
                    try{
                        rk3568_camera::FecWarpTimings timing;
                        region_bgr=fec_warp->Warp(frame,transform,&timing);
                        g_warp_ms=ElapsedMs(stage_started);g_warp_backend="fec";
                        g_fec_mesh_ms=timing.mesh_ms;g_fec_hardware_ms=timing.hardware_ms;g_fec_color_ms=timing.color_ms;
                    }catch(const std::exception&){
                        std::cerr<<"FEC processing failed; using CPU warp\n";
                        fec_warp.reset();
                    }
                }
#endif
                double crop_ms=0.0;
                cv::Mat paper;
                if(region_bgr.empty()){
                    stage_started=Clock::now();
                    paper=rga.CropNv12ToBgr(frame,transform.source_bounds);
                    crop_ms=ElapsedMs(stage_started);
                }
                capture.Requeue(frame);
                requeued = true;

                stage_started = Clock::now();
                capture_operation = "perspective_warp";
                if(region_bgr.empty()){
                    region_bgr=rk3568_camera::WarpDocumentRegion(paper,transform);
                    g_warp_ms=ElapsedMs(stage_started);
                }
                const char* image_path = std::getenv("CAPTURE_IMAGE_FILE");
                if (image_path && *image_path) {
                    AtomicWrite(image_path, EncodeCameraJpeg(region_bgr, 95), 0600, false);
                    AtomicWrite(std::string(image_path) + ".json",
                                "{\"capture_id\":\"" + JsonEscape(capture_id) + "\"}", 0600);
                }
                cv::Mat region_rgb;
                cv::cvtColor(region_bgr, region_rgb, cv::COLOR_BGR2RGB);
                const double transform_ms = ElapsedMs(stage_started)+(g_warp_backend=="fec"?g_warp_ms:0.0);
                AtomicWrite(status_path,
                            StagePayload("ocr_running", "final_frame_accepted", frame.sequence,
                                         stability.observations, ElapsedMs(workflow_started),
                                         &detection, capture_id),
                            0644);

                capture_operation = "ocr";
                pending_capture_id = capture_id;
                pending_ocr = std::async(std::launch::async, [&ocr, region_rgb]() {
                    return ocr.RecognizeRgb(region_rgb);
                });
                const cv::Size region_size = region_rgb.size();
                terminal_payload = StagePayload("ocr_running", "recognizing", frame.sequence,
                    stability.observations, 0.0, &detection, capture_id);
                terminal_status_visible = true;
                finish_ocr = [&, capture_id, frame, quality, stable_ms, quality_ms, crop_ms,
                              transform_ms, workflow_started, detection, region_size]
                             (const rk3568_camera::OcrResult& result) {
                double score_sum = 0.0;
                for (const auto& item : result.items) score_sum += item.score;
                const double mean_confidence = result.items.empty()
                                                   ? 0.0
                                                   : score_sum / result.items.size();
                const double post_stable_ms = ElapsedMs(workflow_started);
                // Publish only after the active capture-id check above.
                AtomicWrite(
                    ocr_path,
                    OcrPrivatePayload(capture_id, result, region_size,
                                      mean_confidence, detection, stable_ms, quality_ms,
                                      crop_ms, transform_ms, post_stable_ms),
                    0600);
                NotifyStructuredWorker(structured_socket, capture_id);
                frequency_guard.reset();
                const std::string final_stage = result.items.empty()
                                                    ? "ocr_rejected"
                                                    : "structuring";
                terminal_payload = CompletionPayload(
                    final_stage, result.items.empty() ? "no_ocr_text" : "field_validation_pending",
                    capture_id, frame.sequence, quality, &result, stable_ms, quality_ms,
                    crop_ms, transform_ms, post_stable_ms, mean_confidence,
                    detection);
                if (!result.items.empty()) {
                    structured_started = Clock::now();
                    finish_structured = [=](const rk3568_camera::StructuredFeedback& feedback) {
                        const bool accepted = feedback.status == "accepted";
                        return CompletionPayload(
                            accepted ? "structured_complete" : "structured_rejected",
                            accepted ? "accepted" : "remove_and_reposition",
                            capture_id, frame.sequence, quality, &result, stable_ms, quality_ms,
                            crop_ms, transform_ms, post_stable_ms, mean_confidence,
                            detection, &feedback);
                    };
                }
                AtomicWrite(status_path, terminal_payload, 0644);
                terminal_status_visible = true;
                next_terminal_heartbeat_ns = frame.timestamp_ns + 1000000000ULL;
                };
            } catch (const std::exception& error) {
                if (!requeued) capture.Requeue(frame);
                if (!processing_capture) throw;
                // A failed final frame is terminal; restarting here would retry the same paper.
                frequency_guard.reset();
                finish_structured = {};
                std::cerr << "capture failed at " << capture_operation << ": "
                          << error.what() << std::endl;
                terminal_payload = StagePayload("capture_error", capture_operation + "_failed",
                    frame.sequence, 0, 0.0, &detection, active_capture_id);
                AtomicWrite(status_path, terminal_payload, 0644);
                terminal_status_visible = true;
                next_terminal_heartbeat_ns = frame.timestamp_ns + 1000000000ULL;
            }
        }
        frequency_guard.reset();
        AtomicWrite(status_path, StagePayload("stopped", "signal", 0, 0), 0644);
        return 0;
    } catch (const std::exception& error) {
        try {
            AtomicWrite(status_path,
                        "{\"ok\":false,\"stage\":\"error\",\"error\":\"" +
                            JsonEscape(error.what()) + "\"}",
                        0644);
        } catch (...) {
        }
        std::cerr << "native pipeline failed: " << error.what() << '\n';
        return 1;
    }
}
