#include "mpp_preview_encoder.h"
#include <fstream>
#include <iostream>
#include <chrono>
#include <iterator>

int main(int argc, char** argv) {
    if (argc < 3 || argc > 4) return 2;
    try {
        std::ifstream stream(argv[1], std::ios::binary);
        const std::string nv12((std::istreambuf_iterator<char>(stream)), std::istreambuf_iterator<char>());
        if (nv12.size() != 3840U * 2160U * 3U / 2U) return 2;
        const int quality = argc == 4 ? std::stoi(argv[3]) : 80;
        if (quality < 1 || quality > 99) return 2;
        MppPreviewEncoder encoder(3840, 2160, quality);
        std::string jpeg;
        const auto start = std::chrono::steady_clock::now();
        for (int i = 0; i < 10; ++i) jpeg = encoder.Encode(reinterpret_cast<const unsigned char*>(nv12.data()));
        std::ofstream output(argv[2], std::ios::binary);
        output.write(jpeg.data(), jpeg.size());
        std::cout << "quality=" << quality << " frames=10 mean_ms=" << std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count()/10
                  << " bytes=" << jpeg.size() << "\n";
    } catch(const std::exception& e) { std::cerr << e.what() << '\n'; return 1; }
}
