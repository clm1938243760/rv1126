#ifndef CAMERA_MPP_PREVIEW_ENCODER_H_
#define CAMERA_MPP_PREVIEW_ENCODER_H_

#include <cstring>
#include <stdexcept>
#include <string>
#include <rk_mpi.h>
#include <rk_venc_cfg.h>
#include <rk_venc_rc.h>
#include <mpp_buffer.h>
#include <mpp_frame.h>
#include <mpp_packet.h>
#include <mpp_meta.h>

// Owns a single input/output pair. Caller supplies an independent NV12 copy,
// so the encoder never outlives the capture buffer's dequeue/requeue cycle.
class MppPreviewEncoder {
public:
    MppPreviewEncoder(int width, int height, int quality) : width_(width), height_(height) {
        try {
            Check(mpp_create(&context_, &api_), "mpp_create");
            RK_S64 timeout = 1000;
            Check(api_->control(context_, MPP_SET_OUTPUT_TIMEOUT, &timeout), "output timeout");
            Check(api_->control(context_, MPP_SET_INPUT_TIMEOUT, &timeout), "input timeout");
            Check(mpp_init(context_, MPP_CTX_ENC, MPP_VIDEO_CodingMJPEG), "mpp_init JPEG");
            Check(mpp_enc_cfg_init(&config_), "config init");
            Check(api_->control(context_, MPP_ENC_GET_CFG, config_), "get config");
            Set("codec:type", MPP_VIDEO_CodingMJPEG);
            Set("prep:width", width_); Set("prep:height", height_);
            Set("prep:hor_stride", width_); Set("prep:ver_stride", height_);
            Set("prep:format", MPP_FMT_YUV420SP);
            Set("rc:mode", MPP_ENC_RC_MODE_FIXQP);
            Set("rc:fps_in_num", 5); Set("rc:fps_in_denom", 1);
            Set("rc:fps_out_num", 5); Set("rc:fps_out_denom", 1);
            Set("jpeg:q_factor", quality); Set("jpeg:qf_min", quality); Set("jpeg:qf_max", quality);
            Check(api_->control(context_, MPP_ENC_SET_CFG, config_), "set config");
            Check(mpp_buffer_group_get_internal(&group_, MPP_BUFFER_TYPE_DRM), "buffer group");
            Check(mpp_buffer_get(group_, &input_, width_ * height_ * 3U / 2U), "input buffer");
            Check(mpp_buffer_get(group_, &output_, width_ * height_ * 3U), "output buffer");
        } catch (...) { Cleanup(); throw; }
    }
    ~MppPreviewEncoder() { Cleanup(); }
    MppPreviewEncoder(const MppPreviewEncoder&) = delete;
    MppPreviewEncoder& operator=(const MppPreviewEncoder&) = delete;

    std::string Encode(const unsigned char* nv12) {
        Check(mpp_buffer_sync_begin(input_), "input sync begin");
        std::memcpy(mpp_buffer_get_ptr(input_), nv12, width_ * height_ * 3U / 2U);
        Check(mpp_buffer_sync_end(input_), "input sync end");
        MppFrame frame = nullptr;
        MppPacket packet = nullptr;
        try {
            Check(mpp_frame_init(&frame), "frame init");
            mpp_frame_set_width(frame, width_); mpp_frame_set_height(frame, height_);
            mpp_frame_set_hor_stride(frame, width_); mpp_frame_set_ver_stride(frame, height_);
            mpp_frame_set_fmt(frame, MPP_FMT_YUV420SP);
            mpp_frame_set_buffer(frame, input_);
            Check(mpp_packet_init_with_buffer(&packet, output_), "packet init");
            mpp_packet_set_length(packet, 0);
            Check(mpp_meta_set_packet(mpp_frame_get_meta(frame), KEY_OUTPUT_PACKET, packet), "output metadata");
            Check(api_->encode_put_frame(context_, frame), "put frame");
            mpp_frame_deinit(&frame);
            MppPacket returned = nullptr;
            Check(api_->encode_get_packet(context_, &returned), "get packet");
            if (!returned) throw std::runtime_error("MPP empty JPEG packet");
            if (returned != packet) { mpp_packet_deinit(&packet); packet = returned; }
            const char* data = static_cast<const char*>(mpp_packet_get_pos(packet));
            std::string jpeg(data, mpp_packet_get_length(packet));
            mpp_packet_deinit(&packet);
            if (jpeg.size() < 4 || static_cast<unsigned char>(jpeg[0]) != 0xff ||
                static_cast<unsigned char>(jpeg[1]) != 0xd8 ||
                static_cast<unsigned char>(jpeg[jpeg.size()-2]) != 0xff ||
                static_cast<unsigned char>(jpeg.back()) != 0xd9)
                throw std::runtime_error("MPP incomplete JPEG");
            return jpeg;
        } catch (...) {
            api_->reset(context_);
            if (frame) mpp_frame_deinit(&frame);
            if (packet) mpp_packet_deinit(&packet);
            throw;
        }
    }
private:
    static void Check(MPP_RET code, const char* operation) {
        if (code != MPP_OK) throw std::runtime_error(std::string(operation) + ": " + std::to_string(code));
    }
    void Set(const char* key, int value) { Check(mpp_enc_cfg_set_s32(config_, key, value), key); }
    void Cleanup() {
        if (context_) { mpp_destroy(context_); context_ = nullptr; }
        if (config_) { mpp_enc_cfg_deinit(config_); config_ = nullptr; }
        if (input_) { mpp_buffer_put(input_); input_ = nullptr; }
        if (output_) { mpp_buffer_put(output_); output_ = nullptr; }
        if (group_) { mpp_buffer_group_put(group_); group_ = nullptr; }
    }
    int width_, height_;
    MppCtx context_ = nullptr;
    MppApi* api_ = nullptr;
    MppEncCfg config_ = nullptr;
    MppBufferGroup group_ = nullptr;
    MppBuffer input_ = nullptr, output_ = nullptr;
};
#endif
