<template>
  <section ref="surface" class="camera-preview">
    <div class="preview-toolbar"><span>{{ playing ? `${width} × ${height} · ${fps.toFixed(1)} 帧/秒` : message }}</span>
      <el-button size="small" @click="reconnect">重新连接</el-button></div>
    <div class="preview-center">
      <div class="preview-stage" :style="stageStyle">
        <div class="preview-raw" :style="mediaStyle">
          <video ref="video" autoplay muted playsinline @loadedmetadata="metadata" @playing="playing = true" />
          <svg :viewBox="`0 0 ${live.frame_size?.width || 3840} ${live.frame_size?.height || 2160}`" aria-label="纸张、识别区域和 OCR 边框">
            <polygon v-if="live.paper_detected && live.paper_corners?.length === 4" :points="points(live.paper_corners)" fill="none" stroke="#00ebd5" stroke-width="9" />
            <polygon v-if="live.capture_roi?.length === 4" :points="points(live.capture_roi)" fill="none" stroke="#ffd166" stroke-width="8" stroke-dasharray="24 14" />
            <polygon v-for="(polygon, i) in live.ocr_polygons || []" :key="i" :points="points(polygon)" fill="none" stroke="#ff72d2" stroke-width="5" />
          </svg>
        </div>
      </div>
      <p v-if="!playing" class="preview-message">{{ message }}</p>
    </div>
  </section>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
const props = defineProps({ rotation: {type:Number, default:0}, live: {type:Object, default:()=>({})}, active: {type:Boolean, default:true} });
const surface = ref(null), video = ref(null), width = ref(1920), height = ref(1080), available = ref(500), playing = ref(false), fps = ref(0), message = ref('正在连接摄像头…');
let reader = null, retry = null, observer = null, meter = null, disposed = false, generation = 0, lastFrames = 0, lastTime = 0;
const rotated = computed(()=>props.rotation%180 !== 0);
const scale = computed(()=>Math.min(Math.max(220, available.value)/(rotated.value?height.value:width.value), 620/(rotated.value?width.value:height.value)));
const stageStyle = computed(()=>({width:(rotated.value?height.value:width.value)*scale.value+'px',height:(rotated.value?width.value:height.value)*scale.value+'px'}));
const mediaStyle = computed(()=>({width:width.value*scale.value+'px',height:height.value*scale.value+'px',transform:`translate(-50%,-50%) rotate(${props.rotation}deg)`}));
function metadata(){width.value=video.value.videoWidth || 1920;height.value=video.value.videoHeight || 1080;}
function points(polygon){return polygon.map(p=>p.join(',')).join(' ');}
async function readerScript(){
  if(window.MediaMTXWebRTCReader)return;
  if(!window.__gatewayReaderPromise){window.__gatewayReaderPromise=new Promise((resolve,reject)=>{
    const script=document.createElement('script');script.src='/api/recognition/video/camera/reader.js';
    script.onload=resolve;script.onerror=()=>{window.__gatewayReaderPromise=null;script.remove();reject(Error('reader unavailable'));};document.head.appendChild(script);
  });}
  await window.__gatewayReaderPromise;
}
function stop(){generation++;clearTimeout(retry);if(reader){reader.close();reader=null;}if(video.value){video.value.srcObject=null;}playing.value=false;fps.value=0;lastFrames=0;lastTime=performance.now();}
async function start(){
  if(disposed || !props.active)return;
  const current=++generation;message.value='正在连接摄像头…';
  try{
    await readerScript();await nextTick();if(disposed || !props.active || current!==generation)return;
    reader=new window.MediaMTXWebRTCReader({url:location.origin+'/api/recognition/video/camera/whep',
      onError:()=>{playing.value=false;message.value='视频连接中，正在重连…';},
      onTrack:event=>{if(current!==generation)return;try{event.receiver.playoutDelayHint=0;event.receiver.jitterBufferTarget=0;}catch{}
        video.value.srcObject=event.streams?.[0] || new MediaStream([event.track]);video.value.play().catch(()=>{message.value='请点击重新连接播放画面';});},onDataChannel:()=>{}});
  }catch{message.value='摄像头视频服务尚未就绪，正在重连…';retry=setTimeout(start,2000);}
}
function reconnect(){stop();start();}
watch(()=>props.active,active=>{if(active)start();else stop();});
onMounted(()=>{observer=new ResizeObserver(entries=>{available.value=entries[0].contentRect.width;});observer.observe(surface.value);start();
  lastTime=performance.now();meter=setInterval(()=>{const now=performance.now(), frames=video.value?.getVideoPlaybackQuality?.().totalVideoFrames || 0;
    fps.value=Math.max(0,(frames-lastFrames)*1000/(now-lastTime));lastFrames=frames;lastTime=now;},1000);
});
onUnmounted(()=>{disposed=true;stop();clearInterval(meter);observer?.disconnect();});
</script>

<style scoped>
.camera-preview{width:100%;min-width:0;background:#edf1f4;border-radius:4px;overflow:hidden}.preview-toolbar{padding:8px 12px;display:flex;align-items:center;justify-content:space-between;font-size:12px;color:#47616d;gap:8px}.preview-center{position:relative;min-height:300px;display:flex;justify-content:center;align-items:center}.preview-stage{position:relative;flex:none;overflow:hidden;max-width:100%}.preview-raw{position:absolute;left:50%;top:50%;transform-origin:center}.preview-raw video{display:block;width:100%;height:100%;object-fit:fill}.preview-raw svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}.preview-message{position:absolute;left:12px;right:12px;text-align:center;background:#edf1f4d9;padding:12px;color:#47616d}
</style>
