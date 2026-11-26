#!/bin/bash
set -euo pipefail
# Use the full sensor crop before STREAMON; v4l2src can reset it to 1080p.
# Local RTSP/TCP avoids loopback RTP/UDP packet loss on this board.
restore_path() {
  v4l2-ctl -d "/dev/rv1126b-camera-preview" --set-fmt-video=width=1920,height=1080,pixelformat=NV12 >/dev/null 2>&1 || true
  v4l2-ctl -d "/dev/rv1126b-camera-preview" --set-selection=target=crop,left=0,top=0,width=3840,height=2160 >/dev/null 2>&1 || true
}
trap restore_path EXIT
v4l2-ctl -d "/dev/rv1126b-camera-preview" --set-fmt-video=width=1920,height=1080,pixelformat=NV12
v4l2-ctl -d "/dev/rv1126b-camera-preview" --set-selection=target=crop,left=0,top=0,width=3840,height=2160
v4l2-ctl --silent -d "/dev/rv1126b-camera-preview" --stream-mmap=4 --stream-to=- |
  gst-launch-1.0 -q -e fdsrc fd=0 do-timestamp=true blocksize=3110400 ! \
    rawvideoparse format=nv12 width=1920 height=1080 framerate=30/1 ! \
    queue leaky=downstream max-size-buffers=1 max-size-time=0 max-size-bytes=0 ! \
    mpph264enc bps=12000000 bps-min=6000000 bps-max=20000000 gop=30 rc-mode=0 header-mode=1 profile=100 level=40 qos=true zero-copy-pkt=false ! \
    h264parse config-interval=-1 ! \
    rtspclientsink location=rtsp://127.0.0.1:8555/camera protocols=tcp latency=0
