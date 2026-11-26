#include "fec_document_warp.h"
#include <im2d.h>
#include <rga.h>
#include <linux/videodev2.h>
#include <linux/dma-buf.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <unistd.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <fstream>
#include <stdexcept>
#include <string>
namespace rk3568_camera {
namespace {
using Clock=std::chrono::steady_clock;
double Elapsed(Clock::time_point t){return std::chrono::duration<double,std::milli>(Clock::now()-t).count();}
// SDK kernel ABI: include/uapi/linux/rk-fec-config.h, v0.1.0.
struct __attribute__((packed)) Task {
 int iw,ih,ow,oh,infmt,outfmt;
 int src,dst,lut,istride,ostride,isize,osize,points,ioff,ooff;
 int bic,density,border,cross,buf;int y,u,v;
};
struct __attribute__((packed)) Allocation{int size,fd;};
static_assert(sizeof(Task)==96,"RKFEC v20 task ABI");
class DmaBuffer {
public:
 int fd=-1,capacity=0,owner=-1;void* data=MAP_FAILED;
 ~DmaBuffer(){Reset();}
 void Reset(){
  if(fd>=0){if(owner>=0)ioctl(owner,_IOW('V',BASE_VIDIOC_PRIVATE+2,int),&fd);if(data!=MAP_FAILED)munmap(data,capacity);close(fd);}
  fd=-1;capacity=0;data=MAP_FAILED;owner=-1;
 }
 void Ensure(int device,int bytes){
  if(fd>=0 && capacity>=bytes)return;
  Reset();Allocation a{bytes,-1};
  if(ioctl(device,_IOWR('V',BASE_VIDIOC_PRIVATE+3,Allocation),&a)||a.fd<0)throw std::runtime_error("FEC DMA allocation failed");
  fd=a.fd;owner=device;capacity=bytes;data=mmap(nullptr,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
  if(data==MAP_FAILED){Reset();throw std::runtime_error("FEC DMA mapping failed");}
 }
 void Sync(bool start){dma_buf_sync s{};s.flags=(start?DMA_BUF_SYNC_START:DMA_BUF_SYNC_END)|DMA_BUF_SYNC_WRITE;if(ioctl(fd,DMA_BUF_IOCTL_SYNC,&s))throw std::runtime_error("FEC mesh sync failed");}
};
std::string FecDevice(){
 for(int n=0;n<128;n++){std::ifstream f("/sys/class/video4linux/video"+std::to_string(n)+"/name");std::string name;std::getline(f,name);if(name=="rkfec_offline")return "/dev/video"+std::to_string(n);}
 throw std::runtime_error("FEC offline device unavailable");
}
}
class FecDocumentWarp::Impl {
public:
 int device=-1;DmaBuffer output,mesh;
 Impl(){auto path=FecDevice();device=open(path.c_str(),O_RDWR|O_CLOEXEC);if(device<0)throw std::runtime_error("FEC open failed");}
 ~Impl(){output.Reset();mesh.Reset();if(device>=0)close(device);}
 cv::Mat Warp(const Nv12Frame&frame,const DocumentTransformPlan&plan,FecWarpTimings*timing){
  if(timing)*timing={};
  const int width=plan.recognition_region.width,height=plan.recognition_region.height;
  if(frame.dma_fd<0||frame.width<=0||frame.height<=0||frame.width>8191||frame.height>8191||
     frame.width_stride%16||frame.height_stride!=frame.height||width<=0||height<=0||width>4096||height>4096||plan.homography.type()!=CV_64F)
   throw std::runtime_error("FEC unsupported frame geometry");
  int ow=(width+31)&~31,oh=(height+31)&~31,nx=ow/4+1,ny=oh/4+1;
  auto start=Clock::now();output.Ensure(device,ow*oh*3/2);mesh.Ensure(device,nx*ny*6);
  cv::Mat offset=cv::Mat::eye(3,3,CV_64F);offset.at<double>(0,2)=plan.source_bounds.x;offset.at<double>(1,2)=plan.source_bounds.y;
  cv::Mat inverse=offset*plan.homography.inv();const double* h=inverse.ptr<double>();double sign=0;
  for(int j=0;j<ny;j++)for(int i=0;i<nx;i++){
   double z=h[6]*(i*4)+h[7]*(j*4)+h[8];
   if(!std::isfinite(z)||std::abs(z)<1e-8||(sign && sign*z<0))throw std::runtime_error("FEC singular projective mesh");
   sign=z;
  }
  mesh.Sync(true);auto* p=static_cast<unsigned char*>(mesh.data);
  for(int j=0;j<ny;j++)for(int i=0;i<nx;i++){
   double x=i*4,y=j*4,z=h[6]*x+h[7]*y+h[8];
   double sx=(h[0]*x+h[1]*y+h[2])/z,sy=(h[3]*x+h[4]*y+h[5])/z;
   sx=std::max(double(plan.source_bounds.x),std::min(double(plan.source_bounds.br().x-1),sx));
   sy=std::max(double(plan.source_bounds.y),std::min(double(plan.source_bounds.br().y-1),sy));
   int xi=int(std::floor(sx)),yi=int(std::floor(sy)),xf=int(std::lround((sx-xi)*256)),yf=int(std::lround((sy-yi)*256));
   if(xf==256){xi++;xf=0;}if(yf==256){yi++;yf=0;}
   int pos=(j*nx+i)*6;p[pos]=xi&255;p[pos+1]=xi>>8;p[pos+2]=xf;p[pos+3]=yi&255;p[pos+4]=yi>>8;p[pos+5]=yf;
  }
  mesh.Sync(false);if(timing)timing->mesh_ms=Elapsed(start);
  Task task{frame.width,frame.height,ow,oh,V4L2_PIX_FMT_NV12,V4L2_PIX_FMT_NV12,
   frame.dma_fd,output.fd,mesh.fd,frame.width_stride,ow,frame.width_stride*frame.height*3/2,output.capacity,nx*ny,0,0,0,2,1,0,1,16,128,128};
  start=Clock::now();int ret=ioctl(device,_IOW('V',BASE_VIDIOC_PRIVATE+10,Task),&task);
  int source=frame.dma_fd;ioctl(device,_IOW('V',BASE_VIDIOC_PRIVATE+2,int),&source);
  if(ret)throw std::runtime_error("FEC remap failed");
  if(timing)timing->hardware_ms=Elapsed(start);
  start=Clock::now();cv::Mat storage(oh,ow,CV_8UC3);cv::Mat result=storage(cv::Rect(0,0,width,height));
  rga_buffer_t src=wrapbuffer_fd(output.fd,ow,oh,RK_FORMAT_YCbCr_420_SP,ow,oh);
  rga_buffer_t dst=wrapbuffer_virtualaddr(storage.data,ow,oh,RK_FORMAT_BGR_888,ow,oh);
  rga_buffer_t pattern{};im_rect sr{0,0,ow,oh},dr{0,0,ow,oh},pr{};
  IM_STATUS status=improcess(src,dst,pattern,sr,dr,pr,0);
  if(status<=0)throw std::runtime_error("FEC RGA color conversion failed");
  if(timing)timing->color_ms=Elapsed(start);
  return result;
 }
};
FecDocumentWarp::FecDocumentWarp():impl_(new Impl){}
FecDocumentWarp::~FecDocumentWarp()=default;
cv::Mat FecDocumentWarp::Warp(const Nv12Frame&frame,const DocumentTransformPlan&plan,FecWarpTimings*timing){return impl_->Warp(frame,plan,timing);}
}
