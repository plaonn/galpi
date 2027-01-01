"""Synthetic loopback benchmark. Run with PYTHONPATH=runtime and Playwright installed.

The proxy adds 150 ms round trip and shares 1 Mbit/s across responses.
It serializes chunks on one shared link but is not a real-device emulator; the test fixture bypasses login only
for its isolated synthetic database.
"""
import sys,time,json,threading,http.client,urllib.parse,hashlib
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from test_ui import Page
p=Page();p.setUp();p.c.state();ids=[p.below('H-1',f'Synthetic branch {i}') for i in range(24)]
for ident in ids:
 p.s._run(lambda db,now,n=int(ident[2:]):db.executemany('INSERT INTO messages(chat,sender,text,at) VALUES(?,?,?,?)',[(n,'elm',f'Synthetic {j} '+''.join(hashlib.sha256(f'{n}-{j}-{k}'.encode()).hexdigest() for k in range(12)),now) for j in range(80)]));p.c.seen(ident,10**9)
p.c.say('H-1','COLD synthetic content',cards=[])
port=urllib.parse.urlsplit(p.url).port
class Proxy(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def do_GET(self): self.forward()
 def do_POST(self): self.forward()
 def forward(self):
  try:
   length=int(self.headers.get('Content-Length','0')); body=self.rfile.read(length) if length else None
   time.sleep(self.server.delay/2)
   c=http.client.HTTPConnection('127.0.0.1',port,timeout=45)
   headers={k:v for k,v in self.headers.items() if k.lower() not in ('host','connection')}; c.request(self.command,self.path,body,headers);r=c.getresponse(); data=r.read();time.sleep(self.server.delay/2)
   self.send_response(r.status)
   for k,v in r.getheaders():
    if k.lower() not in ('connection','transfer-encoding','content-length','date','server'): self.send_header(k,v)
   self.send_header('Content-Length',str(len(data)));self.end_headers()
   for i in range(0,len(data),8192):
    chunk=data[i:i+8192]
    with self.server.bandwidth:
     if self.server.rate: time.sleep(len(chunk)/self.server.rate)
     self.wfile.write(chunk);self.wfile.flush()
   c.close()
  except (BrokenPipeError,ConnectionResetError,TimeoutError): pass
try:
 for delay,rate,label in [(.15,125000,'150ms_1Mbps_shared')]:
  proxy=ThreadingHTTPServer(('127.0.0.1',0),Proxy);proxy.delay=delay;proxy.rate=rate;proxy.bandwidth=threading.Lock()
  th=threading.Thread(target=proxy.serve_forever,daemon=True);th.start();url=f'http://127.0.0.1:{proxy.server_port}/'
  for engine in ('chromium','webkit'):
   browser=getattr(p.play,engine).launch()
   for width in (390,):
    ctx=browser.new_context(viewport={'width':width,'height':844});page=ctx.new_page()
    page.add_init_script("new MutationObserver(()=>{if(!window.__first && document.querySelector('#main .bubble')) window.__first=performance.now()}).observe(document,{childList:true,subtree:true})")
    began=time.monotonic();page.goto(url+'#chat/H-1',wait_until='domcontentloaded');page.locator('.composer [type=submit]:not([disabled])').wait_for(timeout=60000);ready=round((time.monotonic()-began)*1000);switch=time.monotonic();page.evaluate("id => { location.hash = '#chat/' + id; }", ids[-1]);page.wait_for_function("id => current?.chat?.id === id && shown === route().key",arg=ids[-1],timeout=60000);transition=round((time.monotonic()-switch)*1000);page.wait_for_function('() => !asking && !prefetchRunning && !prefetchQueue.size',timeout=120000);settled=round((time.monotonic()-began)*1000)
    perf=page.evaluate("() => ({first:window.__first, resources:performance.getEntriesByType('resource').map(x=>({name:new URL(x.name).pathname,duration:x.duration,transfer:x.transferSize,decoded:x.decodedBodySize})),bytes:[...answers.values()].reduce((n,x)=>n+2*x.text.length,0)})")
    print(json.dumps({'label':label,'engine':engine,'width':width,'ready_ms':ready,'transition_ms':transition,'settled_ms':settled,**perf}),flush=True);ctx.close()
   browser.close()
  proxy.shutdown();proxy.server_close()
finally:p.doCleanups()
