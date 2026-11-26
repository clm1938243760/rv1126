#include "jpeg_encode.h"
#include <cassert>
#include <iostream>

void Verify(const cv::Mat& image) {
    const std::string jpeg = EncodeCameraJpeg(image, 95);
    assert(jpeg.size() > 4);
    tjhandle decoder = tjInitDecompress();
    assert(decoder);
    int width=0, height=0, sampling=0, colorspace=0;
    const int code = tjDecompressHeader3(decoder,
        reinterpret_cast<const unsigned char*>(jpeg.data()), jpeg.size(),
        &width, &height, &sampling, &colorspace);
    tjDestroy(decoder);
    assert(code == 0 && width == image.cols && height == image.rows);
}

int main() {
    // Link the same vendor/OpenCV/JPEG archives as production, exercising
    // packed 4K and padded OCR crops without OpenCV's conflicting JPEG entry.
    cv::Mat full(2160,3840,CV_8UC3,cv::Scalar(120,180,230));
    Verify(full);
    cv::Mat storage(600,1200,CV_8UC3,cv::Scalar(30,40,50));
    cv::Mat crop=storage(cv::Rect(4,4,1176,580));
    assert(!crop.isContinuous());
    Verify(crop);
    bool rejected=false;
    try { EncodeCameraJpeg(cv::Mat(),95); } catch(const std::invalid_argument&) { rejected=true; }
    assert(rejected);
    std::cout << "JPEG ABI regression passed: 4K and padded crop\n";
}
