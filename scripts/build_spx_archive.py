"""Build regular-session cash-index candles from the CT minute archive and Yahoo tail."""
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import gzip,json,urllib.request,sys
ny=ZoneInfo('America/New_York')
early=set('2024-07-03 2024-11-29 2024-12-24 2025-07-03 2025-11-28 2025-12-24 2026-11-27 2026-12-24'.split())
rows={}
def add(dt,prices):
    if dt.year<2024 or dt.second or not 570<=dt.hour*60+dt.minute<(780 if str(dt.date()) in early else 960):return
    if all(prices) and min(prices)>0:
        t=int(dt.timestamp())*1000
        rows[t]=[t,*[round(x,2) for x in prices],0]
# https://huggingface.co/datasets/thillsss/SPX-MES-VIX-data
ct=ZoneInfo('America/Chicago')
for line in open(sys.argv[1]):
    if not line[:4].isdigit() or line[:4]<'2024': continue
    stamp,*prices=line.strip().split(',')
    add(datetime.fromisoformat(stamp).replace(tzinfo=ct).astimezone(ny),list(map(float,prices[:4])))
url='https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?interval=1m&range=7d'
r=json.load(urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=15))['chart']['result'][0]
assert r['meta']['symbol']=='^GSPC'
max_time=max(rows)
q=r['indicators']['quote'][0]
for i,t in enumerate(r['timestamp']):
    if t*1000>max_time: add(datetime.fromtimestamp(t,ny),[q[k][i] for k in ('open','high','low','close')])
from collections import Counter
days=Counter(str(datetime.fromtimestamp(t/1000,ny).date()) for t in rows)
print(len(days),len(rows),[(k,v) for k,v in sorted(days.items()) if v!=(210 if k in early else 390)])
p=Path('data/spx');p.mkdir(exist_ok=True)
with gzip.open(p/'SPX_1m.json.gz','wt') as f:json.dump([rows[t] for t in sorted(rows)],f,separators=(',',':'))
