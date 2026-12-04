#ifndef RK3568_CAMERA_QR_SCANNER_H_
#define RK3568_CAMERA_QR_SCANNER_H_

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include <opencv2/core.hpp>

#include "qr_detector_rknn.h"
#include "rga_preprocessor.h"
#include "v4l2_capture.h"

namespace rk3568_camera {

struct DecodedCode {
    std::string type;
    std::string text;
    std::vector<cv::Point> polygon;
    float det_score = 0.0F;
    std::string source;
};

struct QrScanResult {
    std::vector<DecodedCode> codes;
    std::vector<QrBox> boxes;
    double rga_ms = 0.0;
    double npu_ms = 0.0;
    double decode_ms = 0.0;
    double total_ms = 0.0;
};

class QrScanner {
public:
    explicit QrScanner(const std::string& model_path,
                       float conf_threshold = 0.20F,
                       float iou_threshold = 0.25F);
    ~QrScanner();

    QrScanner(const QrScanner&) = delete;
    QrScanner& operator=(const QrScanner&) = delete;

    QrScanResult ScanNv12(const Nv12Frame& frame,
                          const RgaPreprocessor& rga,
                          bool include_barcodes = false,
                          bool allow_full_fallback = false,
                          bool use_cooldown = true);

    QrScanResult ScanBgr(const cv::Mat& bgr_image,
                         bool include_barcodes = false,
                         bool allow_full_fallback = false);

    void ResetCooldowns();

private:
    struct CooldownEntry {
        QrBox box;
        int failures = 0;
        std::uint64_t until_ns = 0;
    };

    QrScanResult DecodeFromGrayPlane(const unsigned char* gray_data,
                                     int width,
                                     int height,
                                     int stride,
                                     const QrDetectionResult& det,
                                     double rga_ms,
                                     bool include_barcodes,
                                     bool allow_full_fallback,
                                     bool use_cooldown);

    std::unique_ptr<QrDetectorRknn> detector_;
    std::vector<CooldownEntry> failed_cooldowns_;
    int rga_target_w_ = 640;
    int rga_target_h_ = 360;
};

}  // namespace rk3568_camera

#endif  // RK3568_CAMERA_QR_SCANNER_H_
