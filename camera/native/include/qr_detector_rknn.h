#ifndef RK3568_CAMERA_QR_DETECTOR_RKNN_H_
#define RK3568_CAMERA_QR_DETECTOR_RKNN_H_

#include <memory>
#include <string>
#include <vector>

#include <opencv2/core.hpp>

namespace rk3568_camera {

struct QrBox {
    float x1 = 0.0F;
    float y1 = 0.0F;
    float x2 = 0.0F;
    float y2 = 0.0F;
    float score = 0.0F;
};

struct QrDetectionResult {
    std::vector<QrBox> boxes;
    double preprocess_ms = 0.0;
    double inference_ms = 0.0;
    double postprocess_ms = 0.0;
};

class QrDetectorRknn {
public:
    explicit QrDetectorRknn(const std::string& model_path,
                            float conf_threshold = 0.25F,
                            float iou_threshold = 0.25F);
    ~QrDetectorRknn();

    QrDetectorRknn(const QrDetectorRknn&) = delete;
    QrDetectorRknn& operator=(const QrDetectorRknn&) = delete;

    // Runs inference on an RGB888 image (already resized with aspect ratio preserved or arbitrary size).
    // Boxes are returned in original (frame_width x frame_height) pixel coordinates.
    QrDetectionResult DetectRgb(const cv::Mat& rgb_image, int frame_width, int frame_height);

    int input_width() const;
    int input_height() const;

private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace rk3568_camera

#endif  // RK3568_CAMERA_QR_DETECTOR_RKNN_H_
