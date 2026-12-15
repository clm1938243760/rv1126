cmake_minimum_required(VERSION 3.10)

project(rk3568_camera_native LANGUAGES C CXX)

if(CMAKE_CROSSCOMPILING)
    # Board-side RK libraries are built against the board's newer glibc.  The
    # cross linker must leave those versioned references for runtime resolution.
    add_link_options(-Wl,--allow-shlib-undefined)
endif()

set(CMAKE_CXX_STANDARD 14)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(RKNN_INCLUDE_DIR "/userdata/rknn_model_zoo_ppocr_min/3rdparty/rknpu2/include" CACHE PATH "RKNN headers")
set(RKNN_LIBRARY "/userdata/rknn_model_zoo_ppocr_min/3rdparty/rknpu2/Linux/aarch64/librknnrt.so" CACHE FILEPATH "RKNN runtime")
set(RGA_INCLUDE_DIR "/userdata/rknn_model_zoo_ppocr_min/3rdparty/librga/include" CACHE PATH "RGA headers")
set(RGA_LIBRARY "/userdata/rknn_model_zoo_ppocr_min/3rdparty/librga/Linux/aarch64/librga.so" CACHE FILEPATH "RGA runtime")
set(PPOCR_VENDOR_ROOT "/userdata/rknn_model_zoo_ppocr_min" CACHE PATH "Rockchip PPOCR example source")
set(TURBOJPEG_LIBRARY "${PPOCR_VENDOR_ROOT}/3rdparty/jpeg_turbo/Linux/aarch64/libturbojpeg.a" CACHE FILEPATH "TurboJPEG library")

find_package(OpenCV REQUIRED COMPONENTS core imgcodecs imgproc)
find_package(Threads REQUIRED)

add_library(rk3568_ppocr_vendor STATIC
    ${PPOCR_VENDOR_ROOT}/examples/PPOCR/PPOCR-System/cpp/clipper.cc
    ${PPOCR_VENDOR_ROOT}/examples/PPOCR/PPOCR-System/cpp/postprocess.cc
    vendor/rockchip_ppocr/ppocr_system.cc
    ${PPOCR_VENDOR_ROOT}/utils/file_utils.c
    ${PPOCR_VENDOR_ROOT}/utils/image_utils.c
)
target_include_directories(rk3568_ppocr_vendor PUBLIC
    ${RKNN_INCLUDE_DIR}
    ${RGA_INCLUDE_DIR}
    ${CMAKE_CURRENT_SOURCE_DIR}/vendor/rockchip_ppocr
    ${PPOCR_VENDOR_ROOT}/examples/PPOCR/PPOCR-System/cpp
    ${PPOCR_VENDOR_ROOT}/utils
    ${PPOCR_VENDOR_ROOT}/3rdparty/jpeg_turbo/include
    ${PPOCR_VENDOR_ROOT}/3rdparty/librga/include
    ${PPOCR_VENDOR_ROOT}/3rdparty/rknpu2/include
    ${PPOCR_VENDOR_ROOT}/3rdparty/stb_image
)
target_link_libraries(rk3568_ppocr_vendor PUBLIC
    ${OpenCV_LIBS}
    ${RKNN_LIBRARY}
    ${RGA_LIBRARY}
    ${TURBOJPEG_LIBRARY}
    Threads::Threads
    dl
    m
)

add_library(rk3568_ppocr STATIC src/ppocr_engine.cc)
target_include_directories(rk3568_ppocr PUBLIC include)
target_link_libraries(rk3568_ppocr PUBLIC rk3568_ppocr_vendor)

add_library(rk3568_docaligner STATIC
    src/docaligner_rknn.cc
)
target_include_directories(rk3568_docaligner
    PUBLIC include
    PRIVATE ${RKNN_INCLUDE_DIR}
)
target_link_libraries(rk3568_docaligner
    PUBLIC ${OpenCV_LIBS}
    PRIVATE ${RKNN_LIBRARY}
)

add_library(rk3568_camera_io STATIC
    src/rga_preprocessor.cc
    src/v4l2_capture.cc
)

add_library(rk3568_pipeline_core STATIC
    src/document_transform.cc
    src/frame_quality.cc
    src/npu_frequency_guard.cc
    src/paper_corner_refiner.cc
    src/paper_detection_orientation.cc
    src/paper_stability.cc
    src/structured_feedback.cc
)
target_include_directories(rk3568_pipeline_core PUBLIC include)
target_link_libraries(rk3568_pipeline_core PUBLIC ${OpenCV_LIBS})
target_include_directories(rk3568_camera_io
    PUBLIC include
    PRIVATE ${RGA_INCLUDE_DIR}
)
target_link_libraries(rk3568_camera_io
    PUBLIC ${OpenCV_LIBS}
    PRIVATE ${RGA_LIBRARY}
)

add_executable(rk3568_docaligner_probe
    src/docaligner_probe.cc
)
target_link_libraries(rk3568_docaligner_probe PRIVATE rk3568_docaligner)

add_executable(rk3568_camera_probe
    src/camera_probe.cc
)
target_link_libraries(rk3568_camera_probe
    PRIVATE rk3568_camera_io rk3568_docaligner rk3568_pipeline_core)

enable_testing()
add_executable(rk3568_pipeline_core_tests
    tests/document_transform_test.cc
    tests/paper_stability_test.cc
)

add_executable(rk3568_pipeline_probe src/pipeline_probe.cc)
target_link_libraries(rk3568_pipeline_probe PRIVATE
    rk3568_docaligner rk3568_pipeline_core rk3568_ppocr)
target_link_libraries(rk3568_pipeline_core_tests PRIVATE rk3568_pipeline_core)
target_compile_options(rk3568_pipeline_core_tests PRIVATE -UNDEBUG)
add_test(NAME pipeline_core COMMAND rk3568_pipeline_core_tests)

add_executable(rk3568_native_pipeline_service src/native_pipeline_service.cc)

option(RV1126B_FEC "Enable optional RKFEC v20 document warp backend" OFF)
if(RV1126B_FEC)
  add_library(rv1126b_fec STATIC src/fec_document_warp.cc)
  target_include_directories(rv1126b_fec PUBLIC include PRIVATE ${RGA_INCLUDE_DIR})
  target_link_libraries(rv1126b_fec PUBLIC ${OpenCV_LIBS} ${RGA_LIBRARY})
  target_compile_definitions(rk3568_native_pipeline_service PRIVATE RV1126B_FEC=1)
  target_link_libraries(rk3568_native_pipeline_service PRIVATE rv1126b_fec)
endif()

option(RV1126B_QR_SCANNER "Enable RKNN + ZXing-C++ 4K QR scanner" ON)
if(RV1126B_QR_SCANNER)
  set(ZXING_INCLUDE_DIR "/usr/include" CACHE PATH "ZXing headers root")
  set(ZXING_LIBRARY "ZXing" CACHE FILEPATH "ZXing runtime library")
  add_library(rv1126b_qr_detector STATIC src/qr_detector_rknn.cc)
  target_include_directories(rv1126b_qr_detector PUBLIC include PRIVATE ${RKNN_INCLUDE_DIR})
  target_link_libraries(rv1126b_qr_detector PUBLIC ${OpenCV_LIBS} PRIVATE ${RKNN_LIBRARY})

  add_library(rv1126b_qr_scanner STATIC src/qr_scanner.cc)
  target_compile_features(rv1126b_qr_scanner PUBLIC cxx_std_17)
  target_include_directories(rv1126b_qr_scanner PUBLIC include PRIVATE ${ZXING_INCLUDE_DIR})
  target_link_libraries(rv1126b_qr_scanner PUBLIC rv1126b_qr_detector rk3568_camera_io ${OpenCV_LIBS} PRIVATE ${ZXING_LIBRARY} ${CMAKE_DL_LIBS})

  target_compile_definitions(rk3568_native_pipeline_service PRIVATE RV1126B_QR_SCANNER=1)
  target_link_libraries(rk3568_native_pipeline_service PRIVATE rv1126b_qr_scanner)

  add_executable(rv1126b_qr_scan_probe src/qr_scan_probe.cc)
  target_compile_features(rv1126b_qr_scan_probe PRIVATE cxx_std_17)
  target_link_libraries(rv1126b_qr_scan_probe PRIVATE rv1126b_qr_scanner)
  install(TARGETS rv1126b_qr_scan_probe RUNTIME DESTINATION bin)
endif()
target_link_libraries(rk3568_native_pipeline_service PRIVATE
    rk3568_camera_io rk3568_docaligner rk3568_pipeline_core rk3568_ppocr
    ${TURBOJPEG_LIBRARY})
target_include_directories(rk3568_native_pipeline_service PRIVATE
    ${PPOCR_VENDOR_ROOT}/3rdparty/jpeg_turbo/include)

add_executable(rk3568_rga_crop_probe src/rga_crop_probe.cc)
target_link_libraries(rk3568_rga_crop_probe PRIVATE rk3568_camera_io)

install(TARGETS rk3568_docaligner_probe rk3568_camera_probe rk3568_pipeline_probe
                rk3568_native_pipeline_service
        RUNTIME DESTINATION bin)

option(RV1126B_MPP_PREVIEW "Use MPP JPEG encoder on RV1126B" OFF)
if(RV1126B_MPP_PREVIEW)
  set(MPP_INCLUDE_DIR "/usr/include/rockchip" CACHE PATH "MPP headers")
  set(MPP_LIBRARY "rockchip_mpp" CACHE FILEPATH "MPP runtime")
  target_compile_definitions(rk3568_native_pipeline_service PRIVATE RV1126B_MPP_PREVIEW=1)
  target_include_directories(rk3568_native_pipeline_service PRIVATE ${MPP_INCLUDE_DIR})
  target_link_libraries(rk3568_native_pipeline_service PRIVATE ${MPP_LIBRARY})
  add_executable(rv1126b_mpp_preview_probe src/mpp_preview_probe.cc)
  target_include_directories(rv1126b_mpp_preview_probe PRIVATE include ${MPP_INCLUDE_DIR})
  target_link_libraries(rv1126b_mpp_preview_probe PRIVATE ${MPP_LIBRARY})
endif()

add_executable(rv1126b_jpeg_encode_tests tests/jpeg_encode_test.cc)
target_include_directories(rv1126b_jpeg_encode_tests PRIVATE include ${PPOCR_VENDOR_ROOT}/3rdparty/jpeg_turbo/include)
target_link_libraries(rv1126b_jpeg_encode_tests PRIVATE rk3568_ppocr ${TURBOJPEG_LIBRARY})
target_compile_options(rv1126b_jpeg_encode_tests PRIVATE -UNDEBUG)
add_test(NAME jpeg_encode COMMAND rv1126b_jpeg_encode_tests)
