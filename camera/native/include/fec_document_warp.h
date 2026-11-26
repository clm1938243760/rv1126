#ifndef RV1126B_FEC_DOCUMENT_WARP_H
#define RV1126B_FEC_DOCUMENT_WARP_H
#include "document_transform.h"
#include "v4l2_capture.h"
#include <memory>
namespace rk3568_camera {
struct FecWarpTimings { double mesh_ms=0, hardware_ms=0, color_ms=0; };
class FecDocumentWarp {
public:
    FecDocumentWarp();
    ~FecDocumentWarp();
    FecDocumentWarp(const FecDocumentWarp&)=delete;
    FecDocumentWarp& operator=(const FecDocumentWarp&)=delete;
    cv::Mat Warp(const Nv12Frame&,const DocumentTransformPlan&,FecWarpTimings*);
private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};
}
#endif
