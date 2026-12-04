#include "qr_scanner.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <dlfcn.h>
#include <mutex>
#include <set>
#include <stdexcept>
#include <utility>

#include <opencv2/imgproc.hpp>
#include <ZXing/BarcodeFormat.h>
#include <ZXing/ImageView.h>
#include <ZXing/ReadBarcode.h>
#include <ZXing/ReaderOptions.h>

namespace rk3568_camera {
namespace {

using Clock = std::chrono::steady_clock;

double ElapsedMs(Clock::time_point started) {
    return std::chrono::duration<double, std::milli>(Clock::now() - started).count();
}

std::uint64_t NowMonotonicNs() {
    return static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count());
}

bool SameQrRegion(const QrBox& a, const QrBox& b) {
    const float xx1 = std::max(a.x1, b.x1);
    const float yy1 = std::max(a.y1, b.y1);
    const float xx2 = std::min(a.x2, b.x2);
    const float yy2 = std::min(a.y2, b.y2);
    const float w = std::max(0.0F, xx2 - xx1);
    const float h = std::max(0.0F, yy2 - yy1);
    const float inter = w * h;
    const float area_a = std::max(0.0F, a.x2 - a.x1) * std::max(0.0F, a.y2 - a.y1);
    const float area_b = std::max(0.0F, b.x2 - b.x1) * std::max(0.0F, b.y2 - b.y1);
    const float denom = area_a + area_b - inter;
    const float iou = denom > 1e-6F ? inter / denom : 0.0F;
    const float min_area = std::min(area_a, area_b);
    const float contain = min_area > 1e-6F ? inter / min_area : 0.0F;
    return iou > 0.30F || contain > 0.60F;
}

std::string NormalizeFormatName(ZXing::BarcodeFormat format) {
    if (format == ZXing::BarcodeFormat::QRCode) return "QR-Code";
    if (format == ZXing::BarcodeFormat::MicroQRCode) return "Micro-QR";
    return ZXing::ToString(format);
}

struct ZBarApi {
    using ScannerCreateFn = void* (*)();
    using ScannerDestroyFn = void (*)(void*);
    using ScannerSetConfigFn = int (*)(void*, int, int, int);
    using ImageCreateFn = void* (*)();
    using ImageDestroyFn = void (*)(void*);
    using ImageSetFormatFn = void (*)(void*, unsigned long);
    using ImageSetSizeFn = void (*)(void*, unsigned int, unsigned int);
    using ImageSetDataFn = void (*)(void*, const void*, unsigned long, void*);
    using ScanImageFn = int (*)(void*, void*);
    using FirstSymbolFn = const void* (*)(const void*);
    using NextSymbolFn = const void* (*)(const void*);
    using SymbolTypeFn = int (*)(const void*);
    using SymbolNameFn = const char* (*)(int);
    using SymbolDataFn = const char* (*)(const void*);
    using SymbolDataLenFn = unsigned int (*)(const void*);
    using SymbolLocSizeFn = unsigned int (*)(const void*);
    using SymbolLocCoordFn = int (*)(const void*, unsigned int);

    bool available = false;
    ScannerCreateFn scanner_create = nullptr;
    ScannerDestroyFn scanner_destroy = nullptr;
    ScannerSetConfigFn scanner_set_config = nullptr;
    ImageCreateFn image_create = nullptr;
    ImageDestroyFn image_destroy = nullptr;
    ImageSetFormatFn image_set_format = nullptr;
    ImageSetSizeFn image_set_size = nullptr;
    ImageSetDataFn image_set_data = nullptr;
    ScanImageFn scan_image = nullptr;
    FirstSymbolFn first_symbol = nullptr;
    NextSymbolFn next_symbol = nullptr;
    SymbolTypeFn symbol_type = nullptr;
    SymbolNameFn symbol_name = nullptr;
    SymbolDataFn symbol_data = nullptr;
    SymbolDataLenFn symbol_data_len = nullptr;
    SymbolLocSizeFn symbol_loc_size = nullptr;
    SymbolLocCoordFn symbol_loc_x = nullptr;
    SymbolLocCoordFn symbol_loc_y = nullptr;
};

const ZBarApi& GetZBarApi() {
    static ZBarApi api;
    static std::once_flag once;
    std::call_once(once, []() {
        void* handle = dlopen("libzbar.so.0", RTLD_LAZY);
        if (!handle) handle = dlopen("libzbar.so", RTLD_LAZY);
        if (!handle) return;
        auto load = [handle](const char* name) -> void* { return dlsym(handle, name); };
        api.scanner_create = reinterpret_cast<ZBarApi::ScannerCreateFn>(load("zbar_image_scanner_create"));
        api.scanner_destroy = reinterpret_cast<ZBarApi::ScannerDestroyFn>(load("zbar_image_scanner_destroy"));
        api.scanner_set_config = reinterpret_cast<ZBarApi::ScannerSetConfigFn>(load("zbar_image_scanner_set_config"));
        api.image_create = reinterpret_cast<ZBarApi::ImageCreateFn>(load("zbar_image_create"));
        api.image_destroy = reinterpret_cast<ZBarApi::ImageDestroyFn>(load("zbar_image_destroy"));
        api.image_set_format = reinterpret_cast<ZBarApi::ImageSetFormatFn>(load("zbar_image_set_format"));
        api.image_set_size = reinterpret_cast<ZBarApi::ImageSetSizeFn>(load("zbar_image_set_size"));
        api.image_set_data = reinterpret_cast<ZBarApi::ImageSetDataFn>(load("zbar_image_set_data"));
        api.scan_image = reinterpret_cast<ZBarApi::ScanImageFn>(load("zbar_scan_image"));
        api.first_symbol = reinterpret_cast<ZBarApi::FirstSymbolFn>(load("zbar_image_first_symbol"));
        api.next_symbol = reinterpret_cast<ZBarApi::NextSymbolFn>(load("zbar_symbol_next"));
        api.symbol_type = reinterpret_cast<ZBarApi::SymbolTypeFn>(load("zbar_symbol_get_type"));
        api.symbol_name = reinterpret_cast<ZBarApi::SymbolNameFn>(load("zbar_get_symbol_name"));
        api.symbol_data = reinterpret_cast<ZBarApi::SymbolDataFn>(load("zbar_symbol_get_data"));
        api.symbol_data_len = reinterpret_cast<ZBarApi::SymbolDataLenFn>(load("zbar_symbol_get_data_length"));
        api.symbol_loc_size = reinterpret_cast<ZBarApi::SymbolLocSizeFn>(load("zbar_symbol_get_loc_size"));
        api.symbol_loc_x = reinterpret_cast<ZBarApi::SymbolLocCoordFn>(load("zbar_symbol_get_loc_x"));
        api.symbol_loc_y = reinterpret_cast<ZBarApi::SymbolLocCoordFn>(load("zbar_symbol_get_loc_y"));
        api.available = api.scanner_create && api.scanner_destroy && api.scanner_set_config &&
                        api.image_create && api.image_destroy && api.image_set_format &&
                        api.image_set_size && api.image_set_data && api.scan_image &&
                        api.first_symbol && api.next_symbol && api.symbol_type &&
                        api.symbol_name && api.symbol_data && api.symbol_data_len &&
                        api.symbol_loc_size && api.symbol_loc_x && api.symbol_loc_y;
    });
    return api;
}

bool DecodeWithZBar(const cv::Mat& gray,
                    bool include_barcodes,
                    int offset_x,
                    int offset_y,
                    float inv_scale_x,
                    float inv_scale_y,
                    int frame_w,
                    int frame_h,
                    float det_score,
                    const std::string& source,
                    std::set<std::pair<std::string, std::string>>& seen,
                    std::vector<DecodedCode>& out) {
    const ZBarApi& api = GetZBarApi();
    if (!api.available || gray.empty() || gray.type() != CV_8UC1) return false;
    cv::Mat cont = gray.isContinuous() ? gray : gray.clone();
    void* scanner = api.scanner_create();
    void* zimg = api.image_create();
    if (!scanner || !zimg) {
        if (zimg) api.image_destroy(zimg);
        if (scanner) api.scanner_destroy(scanner);
        return false;
    }
    constexpr int kZBarNone = 0;
    constexpr int kZBarQrCode = 64;
    constexpr int kZBarCfgEnable = 0;
    constexpr unsigned long kFourccY800 = 0x30303859UL;
    if (include_barcodes) {
        api.scanner_set_config(scanner, kZBarNone, kZBarCfgEnable, 1);
    } else {
        api.scanner_set_config(scanner, kZBarNone, kZBarCfgEnable, 0);
        api.scanner_set_config(scanner, kZBarQrCode, kZBarCfgEnable, 1);
    }
    api.image_set_format(zimg, kFourccY800);
    api.image_set_size(zimg, static_cast<unsigned int>(cont.cols), static_cast<unsigned int>(cont.rows));
    api.image_set_data(zimg, cont.data, static_cast<unsigned long>(cont.total()), nullptr);
    api.scan_image(scanner, zimg);

    bool decoded_any = false;
    const void* sym = api.first_symbol(zimg);
    while (sym) {
        const char* raw = api.symbol_data(sym);
        const unsigned int len = api.symbol_data_len(sym);
        if (raw && len > 0) {
            std::string text(raw, len);
            while (!text.empty() && (text.back() == '\0' || text.back() == '\r' || text.back() == '\n' || text.back() == ' ')) {
                text.pop_back();
            }
            if (!text.empty()) {
                const char* raw_type = api.symbol_name(api.symbol_type(sym));
                std::string type = raw_type ? std::string(raw_type) : std::string("QR-Code");
                if (type == "QR-Code" || type == "QRCODE") type = "QR-Code";
                const auto key = std::make_pair(type, text);
                decoded_any = true;
                if (seen.insert(key).second) {
                    DecodedCode item;
                    item.type = type;
                    item.text = text;
                    item.det_score = det_score;
                    item.source = source;
                    const unsigned int loc_size = api.symbol_loc_size(sym);
                    std::vector<cv::Point> pts;
                    pts.reserve(loc_size);
                    for (unsigned int i = 0; i < loc_size; ++i) {
                        const int px = std::max(0, std::min(frame_w - 1,
                            offset_x + static_cast<int>(std::round(api.symbol_loc_x(sym, i) * inv_scale_x))));
                        const int py = std::max(0, std::min(frame_h - 1,
                            offset_y + static_cast<int>(std::round(api.symbol_loc_y(sym, i) * inv_scale_y))));
                        pts.emplace_back(px, py);
                    }
                    if (pts.size() == 4) {
                        item.polygon = std::move(pts);
                    } else if (!pts.empty()) {
                        int min_x = pts[0].x, max_x = pts[0].x, min_y = pts[0].y, max_y = pts[0].y;
                        for (const auto& pt : pts) {
                            min_x = std::min(min_x, pt.x);
                            max_x = std::max(max_x, pt.x);
                            min_y = std::min(min_y, pt.y);
                            max_y = std::max(max_y, pt.y);
                        }
                        item.polygon = {
                            cv::Point(min_x, min_y),
                            cv::Point(max_x, min_y),
                            cv::Point(max_x, max_y),
                            cv::Point(min_x, max_y),
                        };
                    }
                    out.push_back(std::move(item));
                }
            }
        }
        sym = api.next_symbol(sym);
    }
    api.image_destroy(zimg);
    api.scanner_destroy(scanner);
    return decoded_any;
}

ZXing::ReaderOptions BuildOptions(bool include_barcodes,
                                  ZXing::Binarizer binarizer,
                                  bool try_downscale) {
    ZXing::ReaderOptions opts;
    if (include_barcodes) {
        opts.setFormats(ZXing::BarcodeFormat::Any);
    } else {
        opts.setFormats(ZXing::BarcodeFormat::QRCode | ZXing::BarcodeFormat::MicroQRCode);
    }
    opts.setTryHarder(true);
    opts.setTryRotate(true);
    opts.setTryInvert(true);
    opts.setTryDownscale(try_downscale);
    opts.setBinarizer(binarizer);
    opts.setMaxNumberOfSymbols(8);
    return opts;
}

cv::Rect ExpandBoxToCrop(const QrBox& box, int frame_w, int frame_h) {
    const float bw = std::max(1.0F, box.x2 - box.x1);
    const float bh = std::max(1.0F, box.y2 - box.y1);
    const float margin = std::max(24.0F, std::max(bw, bh) * 0.22F);
    const int x1 = std::max(0, static_cast<int>(std::floor(box.x1 - margin)));
    const int y1 = std::max(0, static_cast<int>(std::floor(box.y1 - margin)));
    const int x2 = std::min(frame_w, static_cast<int>(std::ceil(box.x2 + margin)));
    const int y2 = std::min(frame_h, static_cast<int>(std::ceil(box.y2 + margin)));
    return cv::Rect(x1, y1, std::max(0, x2 - x1), std::max(0, y2 - y1));
}

std::vector<cv::Point> PositionToPolygon(const ZXing::Position& pos,
                                         int offset_x,
                                         int offset_y,
                                         float inv_scale_x,
                                         float inv_scale_y,
                                         int frame_w,
                                         int frame_h) {
    auto map_pt = [&](const ZXing::PointI& pt) {
        const int x = std::max(0, std::min(frame_w - 1,
            offset_x + static_cast<int>(std::round(pt.x * inv_scale_x))));
        const int y = std::max(0, std::min(frame_h - 1,
            offset_y + static_cast<int>(std::round(pt.y * inv_scale_y))));
        return cv::Point(x, y);
    };
    return {
        map_pt(pos.topLeft()),
        map_pt(pos.topRight()),
        map_pt(pos.bottomRight()),
        map_pt(pos.bottomLeft()),
    };
}

void AppendUnique(const ZXing::Results& found,
                  int offset_x,
                  int offset_y,
                  float inv_scale_x,
                  float inv_scale_y,
                  int frame_w,
                  int frame_h,
                  float det_score,
                  const std::string& source,
                  std::set<std::pair<std::string, std::string>>& seen,
                  std::vector<DecodedCode>& out) {
    for (const auto& r : found) {
        if (!r.isValid()) continue;
        const std::string text = r.text();
        if (text.empty()) continue;
        const std::string type = NormalizeFormatName(r.format());
        const auto key = std::make_pair(type, text);
        if (!seen.insert(key).second) continue;
        DecodedCode item;
        item.type = type;
        item.text = text;
        item.polygon = PositionToPolygon(
            r.position(), offset_x, offset_y, inv_scale_x, inv_scale_y, frame_w, frame_h);
        item.det_score = det_score;
        item.source = source;
        out.push_back(std::move(item));
    }
}

ZXing::Results DecodeEnhancedPatch(const cv::Mat& raw_patch,
                                   bool include_barcodes,
                                   float* used_scale_x,
                                   float* used_scale_y) {
    cv::Mat patch = raw_patch;
    float scale_x = 1.0F;
    float scale_y = 1.0F;
    const int min_side = std::min(patch.cols, patch.rows);
    if (min_side < 280) {
        scale_x = 2.0F;
        scale_y = 2.0F;
        cv::resize(patch, patch, cv::Size(), scale_x, scale_y, cv::INTER_CUBIC);
    }
    *used_scale_x = scale_x;
    *used_scale_y = scale_y;

    // Pass 2a: CLAHE for strong phone-screen glare or shadows
    cv::Mat clahe_img;
    auto clahe = cv::createCLAHE(3.0, cv::Size(8, 8));
    clahe->apply(patch, clahe_img);
    {
        ZXing::ImageView view(clahe_img.data, clahe_img.cols, clahe_img.rows,
                              ZXing::ImageFormat::Lum, static_cast<int>(clahe_img.step));
        auto res = ZXing::ReadBarcodes(
            view, BuildOptions(include_barcodes, ZXing::Binarizer::LocalAverage, true));
        if (!res.empty()) return res;
    }

    // Pass 2b: Unsharp mask + GlobalHistogram for slight defocus / low-contrast print
    cv::Mat blurred, sharp;
    cv::GaussianBlur(clahe_img, blurred, cv::Size(0, 0), 1.5);
    cv::addWeighted(clahe_img, 1.8, blurred, -0.8, 0, sharp);
    {
        ZXing::ImageView view(sharp.data, sharp.cols, sharp.rows,
                              ZXing::ImageFormat::Lum, static_cast<int>(sharp.step));
        auto res = ZXing::ReadBarcodes(
            view, BuildOptions(include_barcodes, ZXing::Binarizer::GlobalHistogram, true));
        if (!res.empty()) return res;
    }

    // Pass 2c: Aspect-ratio normalization for thermally stretched / tilted rectangular QR crops
    const float aspect = static_cast<float>(patch.cols) / static_cast<float>(std::max(1, patch.rows));
    if (aspect < 0.86F || aspect > 1.16F) {
        const int sq = std::max(patch.cols, patch.rows);
        cv::Mat squared;
        cv::resize(clahe_img, squared, cv::Size(sq, sq), 0.0, 0.0, cv::INTER_CUBIC);
        ZXing::ImageView view(squared.data, squared.cols, squared.rows,
                              ZXing::ImageFormat::Lum, static_cast<int>(squared.step));
        auto res = ZXing::ReadBarcodes(
            view, BuildOptions(include_barcodes, ZXing::Binarizer::LocalAverage, true));
        if (!res.empty()) {
            *used_scale_x = static_cast<float>(sq) / static_cast<float>(raw_patch.cols);
            *used_scale_y = static_cast<float>(sq) / static_cast<float>(raw_patch.rows);
            return res;
        }
    }
    return {};
}

}  // namespace

QrScanner::QrScanner(const std::string& model_path,
                     float conf_threshold,
                     float iou_threshold)
    : detector_(new QrDetectorRknn(model_path, conf_threshold, iou_threshold)) {
    rga_target_w_ = detector_->input_width();
    rga_target_h_ = detector_->input_height();
}

QrScanner::~QrScanner() = default;

void QrScanner::ResetCooldowns() {
    failed_cooldowns_.clear();
}

QrScanResult QrScanner::ScanNv12(const Nv12Frame& frame,
                                 const RgaPreprocessor& rga,
                                 bool include_barcodes,
                                 bool allow_full_fallback,
                                 bool use_cooldown) {
    if (!frame.valid || frame.virtual_address == nullptr || frame.width <= 0 || frame.height <= 0) {
        throw std::invalid_argument("invalid NV12 frame for QR scanning");
    }
    const auto total_started = Clock::now();

    // Compute even-aligned aspect-preserving RGA target inside detector input box.
    const float scale = std::min(
        static_cast<float>(detector_->input_width()) / static_cast<float>(frame.width),
        static_cast<float>(detector_->input_height()) / static_cast<float>(frame.height));
    int rga_w = std::max(16, static_cast<int>(std::round(frame.width * scale)) & ~1);
    int rga_h = std::max(16, static_cast<int>(std::round(frame.height * scale)) & ~1);
    rga_w = std::min(rga_w, detector_->input_width() & ~1);
    rga_h = std::min(rga_h, detector_->input_height() & ~1);

    const auto rga_started = Clock::now();
    cv::Mat rgb_small = rga.ResizeNv12ToRgb(frame, rga_w, rga_h);
    const double rga_ms = ElapsedMs(rga_started);

    const QrDetectionResult det = detector_->DetectRgb(rgb_small, frame.width, frame.height);
    const int stride = frame.width_stride > 0 ? frame.width_stride : frame.width;
    QrScanResult res = DecodeFromGrayPlane(
        frame.virtual_address, frame.width, frame.height, stride,
        det, rga_ms, include_barcodes, allow_full_fallback, use_cooldown);
    res.total_ms = ElapsedMs(total_started);
    return res;
}

QrScanResult QrScanner::ScanBgr(const cv::Mat& bgr_image,
                                bool include_barcodes,
                                bool allow_full_fallback) {
    if (bgr_image.empty() || bgr_image.type() != CV_8UC3) {
        throw std::invalid_argument("ScanBgr expects a non-empty CV_8UC3 image");
    }
    const auto total_started = Clock::now();
    const auto pre_started = Clock::now();
    cv::Mat rgb_image;
    cv::cvtColor(bgr_image, rgb_image, cv::COLOR_BGR2RGB);
    cv::Mat gray;
    cv::cvtColor(bgr_image, gray, cv::COLOR_BGR2GRAY);
    const double rga_ms = ElapsedMs(pre_started);

    const QrDetectionResult det = detector_->DetectRgb(rgb_image, bgr_image.cols, bgr_image.rows);
    QrScanResult res = DecodeFromGrayPlane(
        gray.data, gray.cols, gray.rows, static_cast<int>(gray.step),
        det, rga_ms, include_barcodes, allow_full_fallback, false);
    res.total_ms = ElapsedMs(total_started);
    return res;
}

QrScanResult QrScanner::DecodeFromGrayPlane(const unsigned char* gray_data,
                                            int width,
                                            int height,
                                            int stride,
                                            const QrDetectionResult& det,
                                            double rga_ms,
                                            bool include_barcodes,
                                            bool allow_full_fallback,
                                            bool use_cooldown) {
    QrScanResult out;
    out.boxes = det.boxes;
    out.rga_ms = rga_ms;
    out.npu_ms = det.preprocess_ms + det.inference_ms + det.postprocess_ms;

    const auto decode_started = Clock::now();
    const std::uint64_t now_ns = NowMonotonicNs();
    if (use_cooldown && !failed_cooldowns_.empty()) {
        failed_cooldowns_.erase(
            std::remove_if(failed_cooldowns_.begin(), failed_cooldowns_.end(),
                           [now_ns](const CooldownEntry& entry) {
                               return entry.until_ns > 0 && now_ns >= entry.until_ns;
                           }),
            failed_cooldowns_.end());
    }
    std::set<std::pair<std::string, std::string>> seen;
    const ZXing::ReaderOptions crop_opts =
        BuildOptions(include_barcodes, ZXing::Binarizer::LocalAverage, true);

    for (const auto& box : det.boxes) {
        const cv::Rect crop = ExpandBoxToCrop(box, width, height);
        if (crop.width < 24 || crop.height < 24) continue;

        if (use_cooldown) {
            bool in_cooldown = false;
            for (const auto& entry : failed_cooldowns_) {
                if (entry.until_ns > now_ns && SameQrRegion(entry.box, box)) {
                    in_cooldown = true;
                    break;
                }
            }
            if (in_cooldown) continue;
        }

        // Pass 1: Zero-copy directly on the full-resolution 4K Y-plane
        const unsigned char* crop_ptr = gray_data + static_cast<std::size_t>(crop.y) * stride + crop.x;
        ZXing::ImageView crop_view(crop_ptr, crop.width, crop.height, ZXing::ImageFormat::Lum, stride);
        auto found = ZXing::ReadBarcodes(crop_view, crop_opts);
        if (!found.empty()) {
            AppendUnique(found, crop.x, crop.y, 1.0F, 1.0F, width, height,
                         box.score, "npu_crop", seen, out.codes);
            if (use_cooldown) {
                failed_cooldowns_.erase(
                    std::remove_if(failed_cooldowns_.begin(), failed_cooldowns_.end(),
                                   [&box](const CooldownEntry& entry) { return SameQrRegion(entry.box, box); }),
                    failed_cooldowns_.end());
            }
            continue;
        }

        // Pass 2: Local enhancement (upscale small QR + CLAHE / sharpen) on this small ROI only
        cv::Mat roi_view(crop.height, crop.width, CV_8UC1,
                         const_cast<unsigned char*>(crop_ptr), static_cast<std::size_t>(stride));
        cv::Mat patch = roi_view.clone();

        // Pass 1.5: Fast ZBar pass on raw 4K crop (~1-2ms); excels on thin-ink thermal medical QRs
        if (DecodeWithZBar(patch, include_barcodes, crop.x, crop.y, 1.0F, 1.0F,
                           width, height, box.score, "npu_crop_zbar", seen, out.codes)) {
            if (use_cooldown) {
                failed_cooldowns_.erase(
                    std::remove_if(failed_cooldowns_.begin(), failed_cooldowns_.end(),
                                   [&box](const CooldownEntry& entry) { return SameQrRegion(entry.box, box); }),
                    failed_cooldowns_.end());
            }
            continue;
        }

        float used_scale_x = 1.0F;
        float used_scale_y = 1.0F;
        auto enhanced_found = DecodeEnhancedPatch(patch, include_barcodes, &used_scale_x, &used_scale_y);
        if (!enhanced_found.empty()) {
            AppendUnique(enhanced_found, crop.x, crop.y, 1.0F / used_scale_x, 1.0F / used_scale_y,
                         width, height,
                         box.score, "npu_crop_enhanced", seen, out.codes);
            if (use_cooldown) {
                failed_cooldowns_.erase(
                    std::remove_if(failed_cooldowns_.begin(), failed_cooldowns_.end(),
                                   [&box](const CooldownEntry& entry) { return SameQrRegion(entry.box, box); }),
                    failed_cooldowns_.end());
            }
            continue;
        }

        if (use_cooldown) {
            bool updated = false;
            for (auto& entry : failed_cooldowns_) {
                if (SameQrRegion(entry.box, box)) {
                    entry.box = box;
                    entry.failures += 1;
                    if (entry.failures >= 3) {
                        entry.until_ns = now_ns + 1500000000ULL;
                    }
                    updated = true;
                    break;
                }
            }
            if (!updated) {
                if (failed_cooldowns_.size() >= 16) {
                    failed_cooldowns_.erase(failed_cooldowns_.begin());
                }
                CooldownEntry entry;
                entry.box = box;
                entry.failures = 1;
                entry.until_ns = 0;
                failed_cooldowns_.push_back(entry);
            }
        }
    }

    // Optional fallback scan on half-res gray plane for 1D barcodes (not detected by qrdet)
    // or periodic full-frame rescue if NPU missed an unusual code.
    if (include_barcodes || (allow_full_fallback && out.codes.empty())) {
        cv::Mat full_gray(height, width, CV_8UC1,
                          const_cast<unsigned char*>(gray_data), static_cast<std::size_t>(stride));
        cv::Mat work;
        float inv_x = 1.0F;
        float inv_y = 1.0F;
        if (std::max(width, height) > 1920) {
            const int tw = std::max(1, width / 2);
            const int th = std::max(1, height / 2);
            cv::resize(full_gray, work, cv::Size(tw, th), 0.0, 0.0, cv::INTER_LINEAR);
            inv_x = static_cast<float>(width) / static_cast<float>(tw);
            inv_y = static_cast<float>(height) / static_cast<float>(th);
        } else {
            work = full_gray;
        }
        ZXing::ReaderOptions fb_opts;
        if (include_barcodes && !out.codes.empty()) {
            // QRs already decoded via 4K NPU crops; only scan 1D barcodes on full frame
            fb_opts.setFormats(ZXing::BarcodeFormat::LinearCodes);
        } else if (include_barcodes) {
            fb_opts.setFormats(ZXing::BarcodeFormat::Any);
        } else {
            fb_opts.setFormats(ZXing::BarcodeFormat::QRCode | ZXing::BarcodeFormat::MicroQRCode);
        }
        fb_opts.setTryHarder(true);
        fb_opts.setTryRotate(true);
        fb_opts.setTryInvert(false);
        fb_opts.setTryDownscale(false);
        fb_opts.setMaxNumberOfSymbols(8);
        ZXing::ImageView fb_view(work.data, work.cols, work.rows,
                                 ZXing::ImageFormat::Lum, static_cast<int>(work.step));
        auto fb_found = ZXing::ReadBarcodes(fb_view, fb_opts);
        AppendUnique(fb_found, 0, 0, inv_x, inv_y, width, height,
                     0.0F, "fallback_full", seen, out.codes);
    }

    out.decode_ms = ElapsedMs(decode_started);
    return out;
}

}  // namespace rk3568_camera
