#ifndef RK3568_CAMERA_PAPER_CORNER_REFINER_H_
#define RK3568_CAMERA_PAPER_CORNER_REFINER_H_

#include <array>
#include <vector>

#include <opencv2/core.hpp>

#include "docaligner_rknn.h"

namespace rk3568_camera {

struct PaperRefinementConfig {
    double margin_ratio = 0.15;
    int tta_modes = 4;
    float min_confidence = 0.50F;
    double min_area_ratio = 0.60;
    double max_area_ratio = 1.65;
    double max_corner_shift_ratio = 0.35;
    double max_mean_corner_shift_ratio = 0.25;
};

cv::Rect BuildCoarseToFineCrop(const PaperDetection& coarse, double margin_ratio = 0.15);
std::vector<int> BuildTtaRotations(int primary_rotation, int tta_modes);
PaperDetection MapCropDetectionToFrame(const PaperDetection& crop_detection,
                                       const cv::Rect& crop,
                                       int frame_width, int frame_height);
std::array<PointF, 4> AlignQuadOrder(const std::array<PointF, 4>& reference,
                                     const std::array<PointF, 4>& candidate);
bool AcceptRefinedQuad(const PaperDetection& coarse,
                       const std::array<PointF, 4>& candidate,
                       const PaperRefinementConfig& config = PaperRefinementConfig());
PaperDetection FuseRefinedCandidates(const PaperDetection& coarse,
                                     const std::vector<PaperDetection>& candidates,
                                     const PaperRefinementConfig& config = PaperRefinementConfig());

}  // namespace rk3568_camera

#endif  // RK3568_CAMERA_PAPER_CORNER_REFINER_H_
