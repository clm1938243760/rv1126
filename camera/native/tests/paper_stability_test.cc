#include "paper_stability.h"
#include "detection_cadence.h"
#include "paper_corner_refiner.h"
#include "paper_detection_orientation.h"
#include "structured_feedback.h"

#include <cassert>
#include <cmath>
#include <iostream>

void RunDocumentTransformTests();

namespace {

rk3568_camera::PaperDetection Detection(float shift_x = 0.0F) {
    rk3568_camera::PaperDetection value;
    value.detected = true;
    value.confidence = 0.9F;
    value.frame_width = 1000;
    value.frame_height = 1000;
    value.corners = {{{100.0F + shift_x, 100.0F},
                      {900.0F + shift_x, 100.0F},
                      {900.0F + shift_x, 900.0F},
                      {100.0F + shift_x, 900.0F}}};
    return value;
}

void TestFourUniqueFramesAndSpan() {
    rk3568_camera::PaperStabilityTracker tracker;
    assert(!tracker.UpdatePresent(1, 0, Detection()).triggered);
    assert(tracker.UpdatePresent(2, 60000000ULL, Detection()).prestable);
    assert(!tracker.UpdatePresent(3, 120000000ULL, Detection()).triggered);
    assert(!tracker.UpdatePresent(3, 190000000ULL, Detection()).triggered);
    const auto stable = tracker.UpdatePresent(4, 190000000ULL, Detection());
    assert(stable.triggered);
    assert(stable.observations == 4);
    assert(stable.stable_span_ns == 190000000ULL);
}

void TestMovementRestartsTracking() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, Detection());
    tracker.UpdatePresent(2, 70000000ULL, Detection());
    const auto moved = tracker.UpdatePresent(3, 140000000ULL, Detection(150.0F));
    assert(!moved.triggered);
    assert(moved.observations == 1);
    assert(moved.reason == "paper_moved");
}

rk3568_camera::PaperDetection CornerDetection(float movement) {
    auto value = Detection();
    value.frame_width = 3840;
    value.frame_height = 2160;
    value.corners = {{{1113.75F, 132.891F},
                      {3429.375F, 342.773F + movement},
                      {3511.875F, 1377.422F},
                      {1049.062F, 1209.199F}}};
    return value;
}

void TestSingleCornerMovementRestartsTracking() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, CornerDetection(0));
    const auto moved = tracker.UpdatePresent(2, 70000000ULL, CornerDetection(120));
    assert(!moved.triggered && moved.observations == 1);
    assert(moved.reason == "paper_moved");
    tracker.UpdatePresent(3, 140000000ULL, CornerDetection(120));
    assert(!tracker.UpdatePresent(4, 210000000ULL, CornerDetection(120)).triggered);
    const auto stable = tracker.UpdatePresent(5, 280000000ULL, CornerDetection(120));
    assert(stable.triggered && stable.observations == 4);
}

void TestCornerDriftAcrossTheWholeStableWindow() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, CornerDetection(0));
    tracker.UpdatePresent(2, 70000000ULL, CornerDetection(41));
    const auto moved = tracker.UpdatePresent(3, 140000000ULL, CornerDetection(82));
    assert(!moved.triggered && moved.observations == 1);
    assert(!tracker.UpdatePresent(4, 210000000ULL, CornerDetection(123)).triggered);
    assert(!tracker.UpdatePresent(5, 280000000ULL, CornerDetection(123)).triggered);
    assert(tracker.UpdatePresent(6, 350000000ULL, CornerDetection(123)).triggered);
}

void TestOppositeCornerJitterCannotPassUsingOnlyTheAnchor() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, CornerDetection(0));
    tracker.UpdatePresent(2, 60000000ULL, CornerDetection(40));
    const auto moved = tracker.UpdatePresent(3, 120000000ULL, CornerDetection(-40));
    assert(moved.reason == "paper_moved" && moved.observations == 1);
    assert(!tracker.UpdatePresent(4, 190000000ULL, CornerDetection(-40)).triggered);
}

void TestSmallCornerJitterStillTriggersOnTheFinalFrame() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, CornerDetection(0));
    tracker.UpdatePresent(2, 60000000ULL, CornerDetection(20));
    tracker.UpdatePresent(3, 120000000ULL, CornerDetection(-10));
    const auto stable = tracker.UpdatePresent(4, 190000000ULL, CornerDetection(5));
    assert(stable.triggered && stable.observations == 4);
    assert(!tracker.UpdatePresent(5, 250000000ULL, CornerDetection(5)).triggered);
}

void TestCornerLimitMatchesEntryThreshold() {
    rk3568_camera::StabilityConfig config;
    assert(config.maximum_corner_shift_pixels == 66.0);
    rk3568_camera::PaperStabilityTracker tracker(config);
    auto initial = Detection();
    auto boundary = initial;
    boundary.corners[1].y += 66.0F;
    tracker.UpdatePresent(1, 0, initial);
    tracker.UpdatePresent(2, 60000000ULL, boundary);
    tracker.UpdatePresent(3, 120000000ULL, boundary);
    assert(tracker.UpdatePresent(4, 190000000ULL, boundary).triggered);

    tracker.Reset();
    boundary.corners[1].y += 0.1F;
    tracker.UpdatePresent(1, 0, initial);
    const auto moved = tracker.UpdatePresent(2, 60000000ULL, boundary);
    assert(moved.reason == "paper_moved" && moved.observations == 1);
}

void TestLockedUntilRemoval() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, Detection());
    tracker.UpdatePresent(2, 70000000ULL, Detection());
    tracker.UpdatePresent(3, 140000000ULL, Detection());
    assert(tracker.UpdatePresent(4, 210000000ULL, Detection()).triggered);
    assert(!tracker.UpdatePresent(5, 280000000ULL, Detection()).triggered);
    assert(!tracker.UpdateMissing(6, 350000000ULL).rearmed);
    assert(!tracker.UpdateMissing(7, 1800000000ULL).rearmed);
    assert(tracker.UpdateMissing(8, 1850000000ULL).rearmed);
    assert(tracker.state() == rk3568_camera::PaperState::kAbsent);
}

void TestCadenceWithMicrosecondCameraTimestamps() {
    rk3568_camera::DetectionCadence cadence;
    assert(cadence.Due(0));
    cadence.AfterDetection(0, false);
    assert(!cadence.Due(33333000));
    assert(cadence.Due(199998000));
    cadence.AfterDetection(199998000, true);
    // First paper observation immediately changes the next deadline to 15 FPS.
    assert(!cadence.Due(233331000));
    assert(cadence.Due(266664000));
    cadence.AfterDetection(266664000, true);
    assert(cadence.Due(333330000));
    cadence.AfterDetection(333330000, true);
    assert(cadence.Due(399996000));
    // No burst of scheduled work after a long OCR call.
    cadence.AfterDetection(3000000000ULL, true);
    assert(!cadence.Due(3000000000ULL));
    assert(cadence.Due(3066666000ULL));
}

void TestReappearanceCancelsRemovalCountdown() {
    rk3568_camera::PaperStabilityTracker tracker;
    tracker.UpdatePresent(1, 0, Detection());
    tracker.UpdatePresent(2, 70000000ULL, Detection());
    tracker.UpdatePresent(3, 140000000ULL, Detection());
    assert(tracker.UpdatePresent(4, 210000000ULL, Detection()).triggered);
    tracker.UpdateMissing(5, 300000000ULL);
    tracker.UpdatePresent(6, 750000000ULL, Detection());
    assert(!tracker.UpdateMissing(7, 850000000ULL).rearmed);
    assert(!tracker.UpdateMissing(8, 2300000000ULL).rearmed);
    assert(tracker.UpdateMissing(9, 2350000000ULL).rearmed);
}

void TestClockwiseDetectionRemap() {
    rk3568_camera::PaperDetection rotated;
    rotated.detected = true;
    rotated.confidence = 0.84F;
    rotated.frame_width = 600;
    rotated.frame_height = 1000;
    rotated.corners = {{{100.0F, 100.0F},
                        {500.0F, 100.0F},
                        {500.0F, 900.0F},
                        {100.0F, 900.0F}}};
    const auto original = rk3568_camera::RemapDetectionFromClockwiseRotation(
        rotated, 1000, 600, 90);
    assert(original.frame_width == 1000);
    assert(original.frame_height == 600);
    assert(original.confidence == rotated.confidence);
    const auto near = [](float actual, float expected) {
        return std::abs(actual - expected) < 0.01F;
    };
    assert(near(original.corners[0].x, 100.0F) &&
           near(original.corners[0].y, 100.0F));
    assert(near(original.corners[1].x, 900.0F) &&
           near(original.corners[1].y, 100.0F));
    assert(near(original.corners[2].x, 900.0F) &&
           near(original.corners[2].y, 500.0F));
    assert(near(original.corners[3].x, 100.0F) &&
           near(original.corners[3].y, 500.0F));
}

void TestStructuredFeedbackProtocol() {
    rk3568_camera::StructuredFeedback feedback;
    const std::string id = "0123456789abcdef0123456789abcdef";
    assert(rk3568_camera::ParseStructuredFeedback(id + " accepted 8 16.5", &feedback));
    assert(feedback.field_count == 8 && feedback.status == "accepted");
    assert(rk3568_camera::ParseStructuredFeedback(id + " review_required 7 20", &feedback));
    assert(!rk3568_camera::ParseStructuredFeedback(id + " unknown 7 20", &feedback));
    assert(!rk3568_camera::ParseStructuredFeedback(id + " accepted -1 20", &feedback));
    assert(!rk3568_camera::ParseStructuredFeedback("wrong accepted 8 20", &feedback));
    assert(!rk3568_camera::ParseStructuredFeedback(id + " accepted 8 nan", &feedback));
    assert(!rk3568_camera::ParseStructuredFeedback(id + " accepted 8 20 extra", &feedback));
}

void TestMedianCornersAndRefiner() {
    // 1. Multi-frame median filters out single-frame corner jitter.
    rk3568_camera::PaperStabilityTracker tracker;
    assert(!tracker.has_corner_history());
    const auto d0 = Detection(0.0F);
    const auto d1 = Detection(10.0F);
    const auto d2 = Detection(2.0F);
    const auto d3 = Detection(4.0F);
    tracker.UpdatePresent(1, 1000000000ULL, d0);
    tracker.UpdatePresent(2, 1080000000ULL, d1);
    tracker.UpdatePresent(3, 1160000000ULL, d2);
    const auto triggered = tracker.UpdatePresent(4, 1240000000ULL, d3);
    assert(triggered.triggered);
    assert(tracker.has_corner_history());
    const auto median = tracker.MedianCorners();
    // Sorted x offsets: 0, 2, 4, 10 -> median = 3.0
    assert(std::abs(median[0].x - (d0.corners[0].x + 3.0F)) < 0.01F);
    tracker.Reset();
    assert(!tracker.has_corner_history());

    // 2. Coarse-to-fine crop is aspect-preserving, clamped, and even-aligned.
    rk3568_camera::PaperDetection coarse;
    coarse.detected = true;
    coarse.confidence = 0.99F;
    coarse.frame_width = 3840;
    coarse.frame_height = 2160;
    coarse.corners = {{{1155.0F, 485.0F}, {3495.0F, 360.0F},
                       {3600.0F, 1315.0F}, {1175.0F, 1360.0F}}};
    const cv::Rect crop = rk3568_camera::BuildCoarseToFineCrop(coarse, 0.15);
    assert(crop.x >= 0 && crop.y >= 0);
    assert(crop.x + crop.width <= 3840 && crop.y + crop.height <= 2160);
    assert((crop.x | crop.y | crop.width | crop.height) % 2 == 0);
    assert(crop.width >= 2600 && crop.height == 2160);

    // Small paper near top-left gets a square even-aligned crop.
    rk3568_camera::PaperDetection small_paper = coarse;
    small_paper.corners = {{{100.0F, 120.0F}, {700.0F, 120.0F},
                            {700.0F, 520.0F}, {100.0F, 520.0F}}};
    const cv::Rect small_crop = rk3568_camera::BuildCoarseToFineCrop(small_paper, 0.15);
    assert((small_crop.x | small_crop.y | small_crop.width | small_crop.height) % 2 == 0);
    assert(std::abs(small_crop.width - small_crop.height) <= 4);

    // 3. TTA rotation list ordering.
    const auto r4 = rk3568_camera::BuildTtaRotations(90, 4);
    assert(r4.size() == 4 && r4[0] == 90 && r4[1] == 270 && r4[2] == 180 && r4[3] == 0);
    const auto r2 = rk3568_camera::BuildTtaRotations(90, 2);
    assert(r2.size() == 2 && r2[0] == 90 && r2[1] == 270);

    // 4. Cyclic shift and reversed winding alignment.
    const std::array<rk3568_camera::PointF, 4> shifted = {
        coarse.corners[2], coarse.corners[3], coarse.corners[0], coarse.corners[1]};
    const auto aligned_shift = rk3568_camera::AlignQuadOrder(coarse.corners, shifted);
    for (std::size_t idx = 0; idx < 4U; ++idx) {
        assert(std::abs(aligned_shift[idx].x - coarse.corners[idx].x) < 0.01F);
        assert(std::abs(aligned_shift[idx].y - coarse.corners[idx].y) < 0.01F);
    }
    const std::array<rk3568_camera::PointF, 4> reversed = {
        coarse.corners[0], coarse.corners[3], coarse.corners[2], coarse.corners[1]};
    const auto aligned_rev = rk3568_camera::AlignQuadOrder(coarse.corners, reversed);
    for (std::size_t idx = 0; idx < 4U; ++idx) {
        assert(std::abs(aligned_rev[idx].x - coarse.corners[idx].x) < 0.01F);
        assert(std::abs(aligned_rev[idx].y - coarse.corners[idx].y) < 0.01F);
    }

    // 5. Guardrails reject non-convex and desk blowout, accept realistic recovery.
    const std::array<rk3568_camera::PointF, 4> good_refined = {
        {{1090.0F, 455.0F}, {3540.0F, 375.0F}, {3610.0F, 1270.0F}, {1145.0F, 1375.0F}}};
    assert(rk3568_camera::AcceptRefinedQuad(coarse, good_refined));
    const std::array<rk3568_camera::PointF, 4> desk_blowout = {
        {{100.0F, 50.0F}, {3800.0F, 50.0F}, {3800.0F, 2100.0F}, {100.0F, 2100.0F}}};
    assert(!rk3568_camera::AcceptRefinedQuad(coarse, desk_blowout));
    const std::array<rk3568_camera::PointF, 4> bowtie = {
        {{1090.0F, 455.0F}, {3610.0F, 1270.0F}, {3540.0F, 375.0F}, {1145.0F, 1375.0F}}};
    assert(!rk3568_camera::AcceptRefinedQuad(coarse, bowtie));

    // 6. 4-way TTA median rejects an outlier orientation and recovers true corners.
    std::vector<rk3568_camera::PaperDetection> cands;
    for (int idx = 0; idx < 3; ++idx) {
        rk3568_camera::PaperDetection c = coarse;
        c.corners = good_refined;
        c.confidence = 0.98F;
        c.corners[0].x += static_cast<float>(idx - 1) * 4.0F;
        cands.push_back(c);
    }
    rk3568_camera::PaperDetection outlier = coarse;
    outlier.corners = desk_blowout;
    outlier.confidence = 0.95F;
    cands.push_back(outlier);
    const auto fused = rk3568_camera::FuseRefinedCandidates(coarse, cands);
    assert(std::abs(fused.corners[0].x - good_refined[0].x) < 0.01F);
    assert(std::abs(fused.corners[0].y - good_refined[0].y) < 0.01F);

    // 7. Fallback to coarse when all candidates fail.
    const auto fallback = rk3568_camera::FuseRefinedCandidates(coarse, {outlier});
    assert(std::abs(fallback.corners[0].x - coarse.corners[0].x) < 0.01F);
}

}  // namespace

int main() {
    {
        rk3568_camera::PaperStabilityTracker manual;
        manual.SetRemovalSpan(300000000ULL);
        const auto immediate = manual.LockPresent(1, 1000000000ULL, Detection());
        assert(immediate.triggered && immediate.observations == 1);
        assert(immediate.stable_span_ns == 0);
        assert(!manual.UpdateMissing(2, 1100000000ULL).rearmed);
        assert(!manual.UpdateMissing(3, 1399000000ULL).rearmed);
        assert(manual.UpdateMissing(4, 1400000000ULL).rearmed);
    }
    RunDocumentTransformTests();
    TestFourUniqueFramesAndSpan();
    TestMovementRestartsTracking();
    TestSingleCornerMovementRestartsTracking();
    TestCornerDriftAcrossTheWholeStableWindow();
    TestOppositeCornerJitterCannotPassUsingOnlyTheAnchor();
    TestSmallCornerJitterStillTriggersOnTheFinalFrame();
    TestCornerLimitMatchesEntryThreshold();
    TestLockedUntilRemoval();
    TestCadenceWithMicrosecondCameraTimestamps();
    TestReappearanceCancelsRemovalCountdown();
    TestClockwiseDetectionRemap();
    TestStructuredFeedbackProtocol();
    TestMedianCornersAndRefiner();
    std::cout << "paper stability tests passed\n";
    return 0;
}
