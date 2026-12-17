// Run after scripts/replay_momentum.py. No market data leaves this machine.
const fs = require('node:fs')
const path = require('node:path')
const { gunzipSync } = require('node:zlib')
const assert = require('node:assert/strict')
const { PineTS } = require('../web/node_modules/pinets')
const root = path.join(__dirname, '..')
const read = p => fs.readFileSync(path.join(root,p))
const name = process.argv[2] || 'BTC_15m'
const minutes = Number(process.argv[3] || 15)
const src = JSON.parse(gunzipSync(read('output/momentum/data/'+name+'.json.gz'))).map(
  ([openTime,open,high,low,close,volume])=>({openTime,open,high,low,close,volume,closeTime:openTime+minutes*60000-1}))
const pine = read('Momentum.pine').toString()
const engine = new PineTS(src,name,String(minutes))
engine.run(pine+'\nplot(strategy.position_size, "testPosition")\n').then(ctx=>{
  const actual = []
  let before = 0
  for (const {time,value} of ctx.plots.testPosition.data) {
    if (value !== before) actual.push([time, Math.sign(value)])
    before = value
  }
  const expected = JSON.parse(read('output/momentum/checks.json'))[name]
  assert.deepEqual(actual, expected)
  console.log(name, src.length, 'bars,', actual.length, 'position changes agree')
}).catch(e=>{ console.error(e.stack.slice(0,2000)); process.exitCode=1 })
