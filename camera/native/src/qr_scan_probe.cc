#include "qr_scanner.h"

#include <iomanip>
#include <iostream>
#include <string>

#include <opencv2/imgcodecs.hpp>

int main(int argc, char** argv) {
    if (argc < 3) {
        std::cerr << "usage: " << argv[0] << " QRDET.rknn IMAGE_PATH [include_barcodes:0|1]\n";
        return 2;
    }
    const std::string model_path = argv[1];
    const std::string image_path = argv[2];
    const bool include_barcodes = argc >= 4 && std::string(argv[3]) == "1";
    try {
        cv::Mat image = cv::imread(image_path, cv::IMREAD_COLOR);
        if (image.empty()) {
            std::cerr << "failed to read image: " << image_path << "\n";
            return 1;
        }
        rk3568_camera::QrScanner scanner(model_path);
        // Warmup once, then measure
        auto res = scanner.ScanBgr(image, include_barcodes, true);
        res = scanner.ScanBgr(image, include_barcodes, true);
        std::cout << std::fixed << std::setprecision(2)
                  << "IMAGE=" << image.cols << "x" << image.rows
                  << " BOXES=" << res.boxes.size()
                  << " CODES=" << res.codes.size()
                  << " prep_ms=" << res.rga_ms
                  << " npu_ms=" << res.npu_ms
                  << " decode_ms=" << res.decode_ms
                  << " total_ms=" << res.total_ms << "\n";
        for (const auto& b : res.boxes) {
            std::cout << "  BOX score=" << b.score
                      << " [" << b.x1 << "," << b.y1 << "," << b.x2 << "," << b.y2 << "]\n";
        }
        for (const auto& c : res.codes) {
            std::cout << "  CODE type=" << c.type
                      << " src=" << c.source
                      << " score=" << c.det_score
                      << " text=" << c.text << "\n";
        }
        return 0;
    } catch (const std::exception& exc) {
        std::cerr << "error: " << exc.what() << "\n";
        return 1;
    }
}
