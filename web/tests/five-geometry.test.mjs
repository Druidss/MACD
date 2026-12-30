import assert from 'node:assert/strict';
import test from 'node:test';
import { fiveName, geometryOf, mergeFiveGeometry, geometrySignature, queueLayoutWrite, persistFiveGeometry } from '../src/ui/fiveGeometry.ts';
import { mirroredLines, mirrorSegment } from '../src/ui/verticalMirror.ts';
import { pngBlob } from '../src/ui/screenshotClipboard.ts';

const frames=['6D','1D','720','360','180'];
function state(){return {version:1,layout:'five-replay',trackSizes:{'five-replay':{rows:[1,1],cols:[1,1,1,1,1,1]},'2h':{rows:[1],cols:[2,1]}},charts:frames.map((timeframe,i)=>({id:'c'+(i+1),symbol:'CBOE:SPX',timeframe,drawings:{version:1,drawings:[{id:'myline'}]},indicators:{manifest:['MACD'],natives:[]},ext:{other:'keep','macd.paneHeights':[{key:'price',study:-1,weight:6},{key:'study:MACD',study:0,weight:4}]}}))};}

test('five-panel height autosave merges only the grid tracks and per-chart pane weights',()=>{
 const old=state(), current=state();current.charts[0].ext['macd.paneHeights'][1].weight=6;current.trackSizes['five-replay'].rows=[2,1];current.charts[0].timeframe='2D';current.charts[0].drawings.drawings=[];
 const result=mergeFiveGeometry(old,geometryOf(current));
 assert.deepEqual(result.trackSizes['five-replay'].rows,[2,1]);assert.deepEqual(result.trackSizes['2h'],old.trackSizes['2h']);
 assert.equal(result.charts[0].ext['macd.paneHeights'][1].weight,6);assert.equal(result.charts[0].ext.other,'keep');
 assert.equal(result.charts[0].timeframe,'6D');assert.deepEqual(result.charts[0].drawings,old.charts[0].drawings);
 assert.equal(old.charts[0].ext['macd.paneHeights'][1].weight,4);assert.notEqual(geometrySignature(geometryOf(old)),geometrySignature(geometryOf(current)));
 assert.equal(fiveName(old.layout,old.charts),'SPX · 五格');assert.equal(fiveName('1',old.charts),undefined);
 assert.equal(fiveName('five-replay',old.charts.map((c,i)=>i===0?{symbol:'BTC:BTCUSDT'}:c)),undefined);
});
test('cloud writes for the same layout are ordered and a failed write does not break the next',async()=>{
 const seen=[]; let release; const one=queueLayoutWrite('test',async()=>{seen.push(1);await new Promise(r=>release=r);throw Error('offline');});
 const two=queueLayoutWrite('test',async()=>{seen.push(2);return 2;});await new Promise(r=>setImmediate(r));assert.deepEqual(seen,[1]);release();await assert.rejects(one);assert.equal(await two,2);assert.deepEqual(seen,[1,2]);
});
const v={id:'v1',type:'vline',visible:true,paneId:'price',anchors:[{time:1000,price:50}],style:{lineColor:'#ff0000',lineWidth:2,lineStyle:'dashed'}};
test('vertical line mirror uses only visible time markers and paints the MACD panel without a stored duplicate',()=>{
 const lines=mirroredLines([v,{...v,id:'hidden',visible:false},{...v,id:'horizontal',type:'hline'}]);
 assert.deepEqual(lines,[{time:1000,pane:'price',color:'#ff0000',width:2,style:'dashed'}]);
 assert.deepEqual(mirrorSegment(lines[0],{top:0,height:60},100),[60,100]);assert.equal(mirrorSegment(lines[0],{top:0,height:100},100),null);
 assert.deepEqual(mirrorSegment({...lines[0],pane:'macd'},{top:0,height:60},100),[0,100]);
 assert.deepEqual(mirroredLines([]),[]);assert.equal(v.paneId,'price');
});
test('chart clipboard path sends real PNG bytes rather than a URL string',async()=>{
 const blob=pngBlob('data:image/png;base64,iVBORw0KGgo=');assert.equal(blob.type,'image/png');assert.deepEqual([...new Uint8Array(await blob.arrayBuffer())],[137,80,78,71,13,10,26,10]);assert.throws(()=>pngBlob('https://example.com/image.png'));
});


test('autosave reads the saved cloud layout and PUTs only the new dimensions',async(t)=>{
 const old=state(), current=state();current.charts[0].ext['macd.paneHeights'][1].weight=8;current.trackSizes['five-replay'].rows=[3,2];current.charts[0].drawings.drawings=[];
 const requests=[];t.mock.method(globalThis,'fetch',async(url,init)=>{
  requests.push([url,init.method]);assert.equal(init.headers['X-Layout'],'1');
  if(init.method==='GET')return Response.json(old);
  const saved=JSON.parse(init.body);assert.deepEqual(saved.trackSizes['five-replay'].rows,[3,2]);assert.equal(saved.charts[0].ext['macd.paneHeights'][1].weight,8);assert.deepEqual(saved.charts[0].drawings,old.charts[0].drawings);return Response.json(true);
 });
 await persistFiveGeometry('SPX · 五格',current,geometryOf(current));assert.equal(requests.length,2);assert.deepEqual(requests.map(r=>r[1]),['GET','PUT']);
});
