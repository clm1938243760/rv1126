#include "paper_corner_refiner.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace rk3568_camera {
namespace {

int EvenFloor(double value) {
    return static_cast<int>(std::floor(value)) & ~1;
}

int EvenCeil(double value) {
    return (static_cast<int>(std::ceil(value)) + 1) & ~1;
}

double SignedTwiceArea(const std::array<PointF, 4>& quad) {
    double sum = 0.0;
    for (std::size_t index = 0; index < 4U; ++index) {
        const PointF& first = quad[index];
        const PointF& second = quad[(index + 1U) % 4U];
        sum += static_cast<double>(first.x) * second.y -
               static_cast<double>(second.x) * first.y;
    }
    return sum;
}

bool IsStrictlyConvex(const std::array<PointF, 4>& quad, double* sign_out) {
    double first_sign = 0.0;
    for (std::size_t index = 0; index < 4U; ++index) {
        const PointF& p0 = quad[index];
        const PointF& p1 = quad[(index + 1U) % 4U];
        const PointF& p2 = quad[(index + 2U) % 4U];
        const double cross =
            (static_cast<double>(p1.x) - p0.x) * (static_cast<double>(p2.y) - p1.y) -
            (static_cast<double>(p1.y) - p0.y) * (static_cast<double>(p2.x) - p1.x);
        if (!std::isfinite(cross) || std::abs(cross) < 1e-3) {
            return false;
        }
        if (first_sign == 0.0) {
            first_sign = cross > 0.0 ? 1.0 : -1.0;
        } else if ((cross > 0.0 ? 1.0 : -1.0) != first_sign) {
            return false;
        }
    }
    if (sign_out != nullptr) {
        *sign_out = first_sign;
    }
    return true;
}

double QuadDiagonal(const std::array<PointF, 4>& quad) {
    const double d02 = std::hypot(static_cast<double>(quad[2].x) - quad[0].x,
                                  static_cast<double>(quad[2].y) - quad[0].y);
    const double d13 = std::hypot(static_cast<double>(quad[3].x) - quad[1].x,
                                  static_cast<double>(quad[3].y) - quad[1].y);
    return std::max(d02, d13);
}

bool AllFinite(const std::array<PointF, 4>& quad) {
    for (const PointF& point : quad) {
        if (!std::isfinite(point.x) || !std::isfinite(point.y)) {
            return false;
        }
    }
    return true;
}

}  // namespace

cv::Rect BuildCoarseToFineCrop(const PaperDetection& coarse, double margin_ratio) {
    if (!coarse.detected || coarse.frame_width < 32 || coarse.frame_height < 32) {
        throw std::invalid_argument("coarse-to-fine crop requires a valid paper detection");
    }
    if (!std::isfinite(margin_ratio) || margin_ratio < 0.0 || margin_ratio > 1.0) {
        throw std::invalid_argument("invalid coarse-to-fine margin ratio");
    }
    double min_x = coarse.frame_width;
    double min_y = coarse.frame_height;
    double max_x = 0.0;
    double max_y = 0.0;
    for (const PointF& point : coarse.corners) {
        if (!std::isfinite(point.x) || !std::isfinite(point.y)) {
            throw std::invalid_argument("coarse paper corners must be finite");
        }
        min_x = std::min(min_x, static_cast<double>(point.x));
        min_y = std::min(min_y, static_cast<double>(point.y));
        max_x = std::max(max_x, static_cast<double>(point.x));
        max_y = std::max(max_y, static_cast<double>(point.y));
    }
    const int max_even_width = coarse.frame_width & ~1;
    const int max_even_height = coarse.frame_height & ~1;
    const double bbox_width = std::max(32.0, max_x - min_x);
    const double bbox_height = std::max(32.0, max_y - min_y);
    const double center_x = 0.5 * (min_x + max_x);
    const double center_y = 0.5 * (min_y + max_y);
    // Aspect-preserving real-image square crop avoids both 16:9 squashing and
    // synthetic letterbox borders that confuse point-regression DocAligner.
    const double side = std::max(bbox_width, bbox_height) * (1.0 + 2.0 * margin_ratio);
    const double crop_w = std::min(static_cast<double>(max_even_width), std::max(128.0, side));
    const double crop_h = std::min(static_cast<double>(max_even_height), std::max(128.0, side));
    const double left_f = std::max(
        0.0, std::min(static_cast<double>(max_even_width) - crop_w, center_x - 0.5 * crop_w));
    const double top_f = std::max(
        0.0, std::min(static_cast<double>(max_even_height) - crop_h, center_y - 0.5 * crop_h));
    const int left = std::max(0, EvenFloor(left_f));
    const int top = std::max(0, EvenFloor(top_f));
    int right = std::min(max_even_width, EvenCeil(left_f + crop_w));
    int bottom = std::min(max_even_height, EvenCeil(top_f + crop_h));
    if (right - left < 32) {
        right = std::min(max_even_width, left + 32);
    }
    if (bottom - top < 32) {
        bottom = std::min(max_even_height, top + 32);
    }
    return cv::Rect(left, top, right - left, bottom - top);
}

std::vector<int> BuildTtaRotations(int primary_rotation, int tta_modes) {
    if (primary_rotation < 0 || primary_rotation > 270 || primary_rotation % 90 != 0) {
        throw std::invalid_argument("invalid primary rotation for TTA");
    }
    std::vector<int> rotations;
    if (tta_modes <= 0) {
        return rotations;
    }
    rotations.push_back(primary_rotation);
    if (tta_modes >= 2) {
        rotations.push_back((primary_rotation + 180) % 360);
    }
    if (tta_modes >= 4) {
        rotations.push_back((primary_rotation + 90) % 360);
        rotations.push_back((primary_rotation + 270) % 360);
    }
    return rotations;
}

PaperDetection MapCropDetectionToFrame(const PaperDetection& crop_detection,
                                       const cv::Rect& crop,
                                       int frame_width, int frame_height) {
    if (crop.width <= 0 || crop.height <= 0 || frame_width <= 0 || frame_height <= 0) {
        throw std::invalid_argument("invalid crop-to-frame mapping geometry");
    }
    PaperDetection mapped = crop_detection;
    mapped.frame_width = frame_width;
    mapped.frame_height = frame_height;
    if (!mapped.detected) {
        return mapped;
    }
    for (PointF& point : mapped.corners) {
        point.x = std::max(0.0F, std::min(static_cast<float>(frame_width),
                                          point.x + static_cast<float>(crop.x)));
        point.y = std::max(0.0F, std::min(static_cast<float>(frame_height),
                                          point.y + static_cast<float>(crop.y)));
    }
    return mapped;
}

std::array<PointF, 4> AlignQuadOrder(const std::array<PointF, 4>& reference,
                                     const std::array<PointF, 4>& candidate) {
    std::array<PointF, 4> oriented = candidate;
    const double ref_area = SignedTwiceArea(reference);
    const double cand_area = SignedTwiceArea(candidate);
    if (ref_area * cand_area < 0.0) {
        std::reverse(oriented.begin(), oriented.end());
    }
    std::array<PointF, 4> best = oriented;
    double best_distance = std::numeric_limits<double>::infinity();
    for (std::size_t shift = 0; shift < 4U; ++shift) {
        double total = 0.0;
        for (std::size_t index = 0; index < 4U; ++index) {
            const PointF& ref_pt = reference[index];
            const PointF& cand_pt = oriented[(index + shift) % 4U];
            total += std::hypot(static_cast<double>(cand_pt.x) - ref_pt.x,
                                static_cast<double>(cand_pt.y) - ref_pt.y);
        }
        if (total < best_distance) {
            best_distance = total;
            for (std::size_t index = 0; index < 4U; ++index) {
                best[index] = oriented[(index + shift) % 4U];
            }
        }
    }
    return best;
}

bool AcceptRefinedQuad(const PaperDetection& coarse,
                       const std::array<PointF, 4>& candidate,
                       const PaperRefinementConfig& config) {
    if (!coarse.detected || coarse.frame_width <= 0 || coarse.frame_height <= 0 ||
        !AllFinite(coarse.corners) || !AllFinite(candidate)) {
        return false;
    }
    const double margin_x = 0.02 * coarse.frame_width;
    const double margin_y = 0.02 * coarse.frame_height;
    for (const PointF& point : candidate) {
        if (point.x < -margin_x || point.x > coarse.frame_width + margin_x ||
            point.y < -margin_y || point.y > coarse.frame_height + margin_y) {
            return false;
        }
    }
    double coarse_sign = 0.0;
    double candidate_sign = 0.0;
    if (!IsStrictlyConvex(candidate, &candidate_sign)) {
        return false;
    }
    if (IsStrictlyConvex(coarse.corners, &coarse_sign) && coarse_sign != candidate_sign) {
        return false;
    }
    const double coarse_area = 0.5 * std::abs(SignedTwiceArea(coarse.corners));
    const double candidate_area = 0.5 * std::abs(SignedTwiceArea(candidate));
    if (coarse_area < 32.0 * 32.0 || candidate_area < 32.0 * 32.0) {
        return false;
    }
    const double area_ratio = candidate_area / coarse_area;
    if (area_ratio < config.min_area_ratio || area_ratio > config.max_area_ratio) {
        return false;
    }
    const double diagonal = QuadDiagonal(coarse.corners);
    if (diagonal < 32.0) {
        return false;
    }
    double max_shift = 0.0;
    double sum_shift = 0.0;
    for (std::size_t index = 0; index < 4U; ++index) {
        const double shift = std::hypot(
            static_cast<double>(candidate[index].x) - coarse.corners[index].x,
            static_cast<double>(candidate[index].y) - coarse.corners[index].y);
        max_shift = std::max(max_shift, shift);
        sum_shift += shift;
    }
    const double mean_shift = sum_shift / 4.0;
    if (max_shift > config.max_corner_shift_ratio * diagonal ||
        mean_shift > config.max_mean_corner_shift_ratio * diagonal) {
        return false;
    }
    return true;
}

PaperDetection FuseRefinedCandidates(const PaperDetection& coarse,
                                     const std::vector<PaperDetection>& candidates,
                                     const PaperRefinementConfig& config) {
    if (!coarse.detected || candidates.empty()) {
        return coarse;
    }
    std::vector<std::array<PointF, 4>> accepted;
    double confidence_sum = 0.0;
    double preprocess_ms = 0.0;
    double inference_ms = 0.0;
    double postprocess_ms = 0.0;
    for (const PaperDetection& candidate : candidates) {
        preprocess_ms += candidate.preprocess_ms;
        inference_ms += candidate.inference_ms;
        postprocess_ms += candidate.postprocess_ms;
        if (!candidate.detected || candidate.confidence < config.min_confidence ||
            !AllFinite(candidate.corners)) {
            continue;
        }
        const std::array<PointF, 4> aligned = AlignQuadOrder(coarse.corners, candidate.corners);
        if (!AcceptRefinedQuad(coarse, aligned, config)) {
            continue;
        }
        accepted.push_back(aligned);
        confidence_sum += candidate.confidence;
    }
    if (accepted.empty()) {
        return coarse;
    }
    std::array<PointF, 4> fused{};
    const std::size_t count = accepted.size();
    const std::size_t mid = count / 2U;
    std::vector<float> xs(count);
    std::vector<float> ys(count);
    for (std::size_t corner = 0; corner < 4U; ++corner) {
        for (std::size_t idx = 0; idx < count; ++idx) {
            xs[idx] = accepted[idx][corner].x;
            ys[idx] = accepted[idx][corner].y;
        }
        std::sort(xs.begin(), xs.end());
        std::sort(ys.begin(), ys.end());
        fused[corner].x = (count % 2U == 1U) ? xs[mid] : 0.5F * (xs[mid - 1U] + xs[mid]);
        fused[corner].y = (count % 2U == 1U) ? ys[mid] : 0.5F * (ys[mid - 1U] + ys[mid]);
        fused[corner].x = std::max(0.0F, std::min(static_cast<float>(coarse.frame_width),
                                                  fused[corner].x));
        fused[corner].y = std::max(0.0F, std::min(static_cast<float>(coarse.frame_height),
                                                  fused[corner].y));
    }
    if (!AcceptRefinedQuad(coarse, fused, config)) {
        return coarse;
    }
    PaperDetection result = coarse;
    result.corners = fused;
    result.confidence = static_cast<float>(confidence_sum / static_cast<double>(count));
    result.preprocess_ms = coarse.preprocess_ms + preprocess_ms;
    result.inference_ms = coarse.inference_ms + inference_ms;
    result.postprocess_ms = coarse.postprocess_ms + postprocess_ms;
    return result;
}

}  // namespace rk3568_camera
