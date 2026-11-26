#ifndef CAMERA_JPEG_ENCODE_H_
#define CAMERA_JPEG_ENCODE_H_

#include <memory>
#include <string>
#include <stdexcept>
#include <opencv2/core.hpp>
#include <turbojpeg.h>

// Use one explicit JPEG API. The vendor OpenCV imgcodecs static archive and
// TurboJPEG archive both export jpeg_CreateCompress. A crash in OpenCV imencode
// reached that symbol; avoid ambiguous symbol resolution in this executable.
inline std::string EncodeCameraJpeg(const cv::Mat& bgr, int quality) {
    if (bgr.empty() || bgr.type() != CV_8UC3 || quality < 1 || quality > 100)
        throw std::invalid_argument("invalid JPEG image or quality");
    struct Destroy { void operator()(void* value) const { if (value) tjDestroy(value); } };
    struct Free { void operator()(unsigned char* value) const { if (value) tjFree(value); } };
    std::unique_ptr<void, Destroy> compressor(tjInitCompress());
    if (!compressor) throw std::runtime_error("TurboJPEG initialization failed");
    unsigned char* bytes = nullptr;
    unsigned long length = 0;
    const int result = tjCompress2(compressor.get(), bgr.data, bgr.cols,
                                  static_cast<int>(bgr.step), bgr.rows, TJPF_BGR,
                                  &bytes, &length, TJSAMP_420, quality, TJFLAG_FASTDCT);
    std::unique_ptr<unsigned char, Free> allocation(bytes);
    if (result != 0) throw std::runtime_error("TurboJPEG encoding failed");
    return std::string(reinterpret_cast<char*>(bytes), length);
}

#endif
