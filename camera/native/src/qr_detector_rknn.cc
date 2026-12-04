#include "qr_detector_rknn.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <vector>

#include <opencv2/imgproc.hpp>
#include <rknn_api.h>

namespace rk3568_camera {
namespace {

using Clock = std::chrono::steady_clock;

double ElapsedMs(Clock::time_point started) {
    return std::chrono::duration<double, std::milli>(Clock::now() - started).count();
}

std::vector<unsigned char> ReadModelFile(const std::string& path) {
    std::ifstream stream(path, std::ios::binary | std::ios::ate);
    if (!stream) {
        throw std::runtime_error("cannot open QR RKNN model: " + path);
    }
    const std::streamsize size = stream.tellg();
    if (size <= 0) {
        throw std::runtime_error("QR RKNN model is empty: " + path);
    }
    stream.seekg(0, std::ios::beg);
    std::vector<unsigned char> data(static_cast<std::size_t>(size));
    if (!stream.read(reinterpret_cast<char*>(data.data()), size)) {
        throw std::runtime_error("cannot read QR RKNN model: " + path);
    }
    return data;
}

void CheckRknn(int code, const char* operation) {
    if (code != RKNN_SUCC) {
        throw std::runtime_error(std::string(operation) + " failed: " + std::to_string(code));
    }
}

float BoxIou(const QrBox& a, const QrBox& b) {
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
    return denom > 1e-6F ? inter / denom : 0.0F;
}

float BoxContainment(const QrBox& a, const QrBox& b) {
    const float xx1 = std::max(a.x1, b.x1);
    const float yy1 = std::max(a.y1, b.y1);
    const float xx2 = std::min(a.x2, b.x2);
    const float yy2 = std::min(a.y2, b.y2);
    const float w = std::max(0.0F, xx2 - xx1);
    const float h = std::max(0.0F, yy2 - yy1);
    const float inter = w * h;
    const float area_a = std::max(0.0F, a.x2 - a.x1) * std::max(0.0F, a.y2 - a.y1);
    const float area_b = std::max(0.0F, b.x2 - b.x1) * std::max(0.0F, b.y2 - b.y1);
    const float min_area = std::min(area_a, area_b);
    return min_area > 1e-6F ? inter / min_area : 0.0F;
}

}  // namespace

class QrDetectorRknn::Impl {
public:
    Impl(const std::string& model_path, float conf_threshold, float iou_threshold)
        : conf_threshold_(conf_threshold), iou_threshold_(iou_threshold) {
        const std::vector<unsigned char> model = ReadModelFile(model_path);
        CheckRknn(rknn_init(&context_, const_cast<unsigned char*>(model.data()),
                            static_cast<uint32_t>(model.size()), 0, nullptr),
                  "rknn_init(qrdet)");
        try {
            QueryContract();
        } catch (...) {
            rknn_destroy(context_);
            context_ = 0;
            throw;
        }
    }

    ~Impl() {
        if (context_ != 0) {
            rknn_destroy(context_);
            context_ = 0;
        }
    }

    int input_width() const { return input_width_; }
    int input_height() const { return input_height_; }

    QrDetectionResult DetectRgb(const cv::Mat& rgb_image, int frame_width, int frame_height) {
        if (rgb_image.empty() || rgb_image.type() != CV_8UC3) {
            throw std::invalid_argument("QrDetectorRknn input must be a non-empty CV_8UC3 RGB image");
        }
        const int orig_w = frame_width > 0 ? frame_width : rgb_image.cols;
        const int orig_h = frame_height > 0 ? frame_height : rgb_image.rows;

        QrDetectionResult result;
        auto started = Clock::now();

        // Letterbox into input_width_ x input_height_ while preserving original aspect ratio.
        const float scale_x = static_cast<float>(input_width_) / static_cast<float>(rgb_image.cols);
        const float scale_y = static_cast<float>(input_height_) / static_cast<float>(rgb_image.rows);
        const float scale_in = std::min(scale_x, scale_y);
        const int new_w = std::max(1, std::min(input_width_, static_cast<int>(std::round(rgb_image.cols * scale_in))));
        const int new_h = std::max(1, std::min(input_height_, static_cast<int>(std::round(rgb_image.rows * scale_in))));
        const int pad_x = (input_width_ - new_w) / 2;
        const int pad_y = (input_height_ - new_h) / 2;

        cv::Mat resized;
        if (rgb_image.cols == new_w && rgb_image.rows == new_h) {
            resized = rgb_image;
        } else {
            cv::resize(rgb_image, resized, cv::Size(new_w, new_h), 0.0, 0.0, cv::INTER_LINEAR);
        }

        if (letterbox_.rows != input_height_ || letterbox_.cols != input_width_) {
            letterbox_.create(input_height_, input_width_, CV_8UC3);
        }
        if (pad_x == 0 && pad_y == 0 && resized.isContinuous()) {
            resized.copyTo(letterbox_);
        } else {
            letterbox_.setTo(cv::Scalar(114, 114, 114));
            resized.copyTo(letterbox_(cv::Rect(pad_x, pad_y, new_w, new_h)));
        }

        rknn_input input;
        std::memset(&input, 0, sizeof(input));
        input.index = 0;
        input.type = RKNN_TENSOR_UINT8;
        input.fmt = RKNN_TENSOR_NHWC;
        input.pass_through = 0;
        input.buf = letterbox_.data;
        input.size = static_cast<uint32_t>(letterbox_.total() * letterbox_.elemSize());
        CheckRknn(rknn_inputs_set(context_, 1, &input), "rknn_inputs_set(qrdet)");
        result.preprocess_ms = ElapsedMs(started);

        started = Clock::now();
        CheckRknn(rknn_run(context_, nullptr), "rknn_run(qrdet)");
        const uint32_t n_get = split_outputs_ ? 2U : 1U;
        rknn_output outputs[2];
        std::memset(outputs, 0, sizeof(outputs));
        outputs[0].index = 0;
        outputs[0].want_float = 1;
        outputs[1].index = 1;
        outputs[1].want_float = 1;
        CheckRknn(rknn_outputs_get(context_, n_get, outputs, nullptr), "rknn_outputs_get(qrdet)");
        result.inference_ms = ElapsedMs(started);

        started = Clock::now();
        std::vector<QrBox> candidates;
        const float to_orig_x = static_cast<float>(orig_w) / static_cast<float>(new_w);
        const float to_orig_y = static_cast<float>(orig_h) / static_cast<float>(new_h);
        auto push_candidate = [&](float cx, float cy, float w, float h, float score) {
            if (w <= 2.0F || h <= 2.0F) return;
            QrBox box;
            box.x1 = std::max(0.0F, std::min(static_cast<float>(orig_w), (cx - 0.5F * w - pad_x) * to_orig_x));
            box.y1 = std::max(0.0F, std::min(static_cast<float>(orig_h), (cy - 0.5F * h - pad_y) * to_orig_y));
            box.x2 = std::max(0.0F, std::min(static_cast<float>(orig_w), (cx + 0.5F * w - pad_x) * to_orig_x));
            box.y2 = std::max(0.0F, std::min(static_cast<float>(orig_h), (cy + 0.5F * h - pad_y) * to_orig_y));
            box.score = score;
            if (box.x2 - box.x1 >= 16.0F && box.y2 - box.y1 >= 16.0F) {
                candidates.push_back(box);
            }
        };

        if (split_outputs_) {
            const float* boxes_data = static_cast<const float*>(outputs[0].buf);
            const float* scores_data = static_cast<const float*>(outputs[1].buf);
            const std::size_t stride = num_anchors_;
            if (channel_first_output_) {
                for (std::size_t i = 0; i < num_anchors_; ++i) {
                    const float score = scores_data[i];
                    if (score < conf_threshold_) continue;
                    push_candidate(boxes_data[0 * stride + i], boxes_data[1 * stride + i],
                                   boxes_data[2 * stride + i], boxes_data[3 * stride + i], score);
                }
            } else {
                for (std::size_t i = 0; i < num_anchors_; ++i) {
                    const float score = scores_data[i];
                    if (score < conf_threshold_) continue;
                    const float* row = boxes_data + i * num_channels_;
                    push_candidate(row[0], row[1], row[2], row[3], score);
                }
            }
        } else {
            const float* data = static_cast<const float*>(outputs[0].buf);
            if (channel_first_output_) {
                // Shape [1, C, N]: row 0..3 = cx, cy, w, h; row 4 = score
                const std::size_t stride = num_anchors_;
                for (std::size_t i = 0; i < num_anchors_; ++i) {
                    const float score = data[4 * stride + i];
                    if (score < conf_threshold_) continue;
                    push_candidate(data[0 * stride + i], data[1 * stride + i],
                                   data[2 * stride + i], data[3 * stride + i], score);
                }
            } else {
                // Shape [1, N, C]
                for (std::size_t i = 0; i < num_anchors_; ++i) {
                    const float* row = data + i * num_channels_;
                    const float score = row[4];
                    if (score < conf_threshold_) continue;
                    push_candidate(row[0], row[1], row[2], row[3], score);
                }
            }
        }
        rknn_outputs_release(context_, n_get, outputs);

        std::sort(candidates.begin(), candidates.end(),
                  [](const QrBox& a, const QrBox& b) { return a.score > b.score; });
        for (const auto& box : candidates) {
            bool suppressed = false;
            for (const auto& kept : result.boxes) {
                if (BoxIou(box, kept) > iou_threshold_ || BoxContainment(box, kept) > 0.55F) {
                    suppressed = true;
                    break;
                }
            }
            if (!suppressed) {
                result.boxes.push_back(box);
                if (result.boxes.size() >= 12) break;
            }
        }
        result.postprocess_ms = ElapsedMs(started);
        return result;
    }

private:
    void QueryContract() {
        rknn_input_output_num io_num;
        std::memset(&io_num, 0, sizeof(io_num));
        CheckRknn(rknn_query(context_, RKNN_QUERY_IN_OUT_NUM, &io_num, sizeof(io_num)),
                  "RKNN_QUERY_IN_OUT_NUM(qrdet)");
        if (io_num.n_input != 1 || io_num.n_output < 1) {
            throw std::runtime_error("unexpected qrdet RKNN input/output count");
        }

        rknn_tensor_attr in_attr;
        std::memset(&in_attr, 0, sizeof(in_attr));
        in_attr.index = 0;
        CheckRknn(rknn_query(context_, RKNN_QUERY_INPUT_ATTR, &in_attr, sizeof(in_attr)),
                  "RKNN_QUERY_INPUT_ATTR(qrdet)");
        if (in_attr.n_dims == 4) {
            if (in_attr.fmt == RKNN_TENSOR_NHWC) {
                input_height_ = static_cast<int>(in_attr.dims[1]);
                input_width_ = static_cast<int>(in_attr.dims[2]);
            } else {
                input_height_ = static_cast<int>(in_attr.dims[2]);
                input_width_ = static_cast<int>(in_attr.dims[3]);
            }
        }
        if (input_width_ <= 0 || input_height_ <= 0) {
            throw std::runtime_error("invalid qrdet RKNN input dimensions");
        }

        rknn_tensor_attr out_attr;
        std::memset(&out_attr, 0, sizeof(out_attr));
        out_attr.index = 0;
        CheckRknn(rknn_query(context_, RKNN_QUERY_OUTPUT_ATTR, &out_attr, sizeof(out_attr)),
                  "RKNN_QUERY_OUTPUT_ATTR(qrdet)");
        if (out_attr.n_dims == 3) {
            const std::size_t d1 = out_attr.dims[1];
            const std::size_t d2 = out_attr.dims[2];
            if (io_num.n_output >= 2 && (d1 == 4 || d2 == 4)) {
                rknn_tensor_attr score_attr;
                std::memset(&score_attr, 0, sizeof(score_attr));
                score_attr.index = 1;
                CheckRknn(rknn_query(context_, RKNN_QUERY_OUTPUT_ATTR, &score_attr, sizeof(score_attr)),
                          "RKNN_QUERY_OUTPUT_ATTR(qrdet.scores)");
                split_outputs_ = true;
                if (d1 == 4 && d2 > d1) {
                    channel_first_output_ = true;
                    num_channels_ = d1;
                    num_anchors_ = d2;
                } else {
                    channel_first_output_ = false;
                    num_anchors_ = d1;
                    num_channels_ = d2;
                }
                if (score_attr.n_elems < num_anchors_) {
                    throw std::runtime_error("qrdet score tensor smaller than box anchors");
                }
            } else if (d1 >= 5 && d1 <= 64 && d2 > d1) {
                split_outputs_ = false;
                channel_first_output_ = true;
                num_channels_ = d1;
                num_anchors_ = d2;
            } else if (d2 >= 5 && d2 <= 64 && d1 > d2) {
                split_outputs_ = false;
                channel_first_output_ = false;
                num_anchors_ = d1;
                num_channels_ = d2;
            } else {
                throw std::runtime_error("unexpected qrdet RKNN output shape");
            }
        } else {
            throw std::runtime_error("expected 3D qrdet RKNN output tensor");
        }
    }

    rknn_context context_ = 0;
    float conf_threshold_ = 0.25F;
    float iou_threshold_ = 0.25F;
    int input_width_ = 640;
    int input_height_ = 384;
    bool split_outputs_ = false;
    bool channel_first_output_ = true;
    std::size_t num_channels_ = 5;
    std::size_t num_anchors_ = 5040;
    cv::Mat letterbox_;
};

QrDetectorRknn::QrDetectorRknn(const std::string& model_path,
                               float conf_threshold,
                               float iou_threshold)
    : impl_(new Impl(model_path, conf_threshold, iou_threshold)) {}

QrDetectorRknn::~QrDetectorRknn() = default;

QrDetectionResult QrDetectorRknn::DetectRgb(const cv::Mat& rgb_image,
                                            int frame_width,
                                            int frame_height) {
    return impl_->DetectRgb(rgb_image, frame_width, frame_height);
}

int QrDetectorRknn::input_width() const { return impl_->input_width(); }
int QrDetectorRknn::input_height() const { return impl_->input_height(); }

}  // namespace rk3568_camera
