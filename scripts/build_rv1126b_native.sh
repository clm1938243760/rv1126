#!/usr/bin/env bash
set -euo pipefail
SOURCE="$(cd "$(dirname "$0")/../camera/native" && pwd)"
WORKSPACE="$(cd "$SOURCE/../../.." && pwd)"
BUILD="${RV_GATEWAY_BUILD:-/home/jvlei123/rv1126b-report-gateway-build}"
SYSROOT="${RV_SYSROOT:-/home/jvlei123/rv1126b-camera-build/sysroot}"
VENDOR="${PPOCR_VENDOR_ROOT:-$WORKSPACE/third_party/rknn_model_zoo-2.0.0}"
cmake -S "$SOURCE" -B "$BUILD/native" \
 -DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=aarch64 \
 -DCMAKE_C_COMPILER=aarch64-linux-gnu-gcc -DCMAKE_CXX_COMPILER=aarch64-linux-gnu-g++ \
 -DCMAKE_BUILD_TYPE=Release -DPPOCR_VENDOR_ROOT="$VENDOR" \
 -DOpenCV_DIR="$VENDOR/3rdparty/opencv/opencv-linux-aarch64/share/OpenCV" \
 -DRKNN_INCLUDE_DIR="$SYSROOT/usr/include" -DRKNN_LIBRARY="$SYSROOT/usr/lib/aarch64-linux-gnu/librknnrt.so" \
 -DRGA_INCLUDE_DIR="$SYSROOT/usr/include/rga" -DRGA_LIBRARY="$SYSROOT/usr/lib/aarch64-linux-gnu/librga.so" \
 -DRV1126B_QR_SCANNER=ON -DZXING_INCLUDE_DIR="$SYSROOT/usr/include" \
 -DZXING_LIBRARY="$SYSROOT/usr/lib/aarch64-linux-gnu/libZXing.so.3" \
 -DRV1126B_MPP_PREVIEW=ON -DMPP_INCLUDE_DIR="$SYSROOT/usr/include/rockchip" \
 -DMPP_LIBRARY="$SYSROOT/usr/lib/aarch64-linux-gnu/librockchip_mpp.so" \
 -DCMAKE_INSTALL_PREFIX="$BUILD/release"
cmake --build "$BUILD/native" --parallel 2
cmake --install "$BUILD/native"
mkdir -p "$SOURCE/../bin"
cp "$BUILD/release/bin/"* "$SOURCE/../bin/"
cp "$BUILD/native/rk3568_pipeline_core_tests" "$BUILD/native/rv1126b_jpeg_encode_tests" "$SOURCE/../bin/"
aarch64-linux-gnu-gcc -O3 -shared -fPIC "$SOURCE/src/screen_match_c.c" -o "$SOURCE/../bin/libscreen_match.so" -lm
