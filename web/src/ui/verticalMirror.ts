import { registerRendererLayer, type SerializedDrawing } from '@luxalgo/vela';

export const VERTICAL_MIRROR_LAYER = 'macd-vertical-line-mirror';
export interface MirroredLine { time:number; pane:string; color:string; width:number; style:string }
export function mirroredLines(docs:readonly SerializedDrawing[]):MirroredLine[] {
  return docs.filter(d=>d.type==='vline' && d.visible!==false && Number.isFinite(d.anchors[0]?.time)).map(d=>({
    time:d.anchors[0].time,pane:d.paneId,color:d.style.lineColor,width:d.style.lineWidth,style:d.style.lineStyle,
  }));
}
// Price-pane drawings keep their native editable/pickable segment. The extension is
// renderer-only; there is never a second drawing that can become orphaned on delete.
export function mirrorSegment(line:MirroredLine,priceBounds:{top:number;height:number},height:number):[number,number] | null {
  if(line.pane==='price') {
    const start=Math.max(0,priceBounds.top+priceBounds.height);
    return start<height?[start,height]:null;
  }
  // Study-origin lines may be synchronized into a chart with another indicator pane
  // identity. Paint the full plot so the time marker is visible on that chart too.
  return height>0?[0,height]:null;
}

registerRendererLayer({
  id:VERTICAL_MIRROR_LAYER,
  placement:'above-data',
  create() {
    let ctx:CanvasRenderingContext2D;
    return {
      mount(canvas) {ctx=canvas.getContext('2d')!;},
      render({data,coords,bounds}) {
        const canvas=ctx.canvas;
        ctx.clearRect(0,0,canvas.width,canvas.height);
        if(!Array.isArray(data)||!coords.barCount||!coords.width||!coords.height)return;
        ctx.save();
        ctx.beginPath();ctx.rect(0,0,coords.toBitmap(coords.width),coords.toBitmap(coords.height));ctx.clip();
        for(const line of data as MirroredLine[]) {
          const x=coords.timeToX(line.time);
          if(!Number.isFinite(x)||x<0||x>coords.width)continue;
          const segment=mirrorSegment(line,bounds,coords.height);
          if(!segment)continue;
          const w=Math.max(1,line.width)*coords.dpr;
          ctx.lineWidth=w;ctx.strokeStyle=line.color;
          ctx.setLineDash(line.style==='dotted'?[w,w*2]:line.style==='dashed'?[w*4,w*3]:[]);
          const px=coords.toBitmap(x);
          ctx.beginPath();ctx.moveTo(px,coords.toBitmap(segment[0]));ctx.lineTo(px,coords.toBitmap(segment[1]));ctx.stroke();
        }
        ctx.restore();
      }
    };
  }
});
