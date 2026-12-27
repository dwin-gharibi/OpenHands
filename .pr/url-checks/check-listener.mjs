import {startStaticServer,parseArgs} from './scripts/static-server.mjs';
import {once} from 'node:events';
import assert from 'node:assert/strict';
const dir = process.argv[2] || 'build';
for (const [host, port, base] of [['127.0.0.1', 0, '/canvas'],['::1', 0, '/canvas'],['localhost',0,'/canvas'],['127.0.0.1',34567,'/'],['::1',34567,'/canvas']]) {
  const config = parseArgs(['--host',host,'--port',String(port),'--dir',dir,'--base-path',base]);
  const lines = [], log = console.log;
  let server;
  try {
    console.log = (...args)=>lines.push(args.join(' '));
    server=await startStaticServer(config);
  } finally {console.log=log}
  const requested=lines.find(l=>l.includes('listening on ')).split('listening on ')[1];
  const addr=server.address();
  const path = base==='/' ? '/' : base+'/';
  const actual='http://'+(host==='::1'?'[::1]':host)+':'+addr.port+path;
  try {
    const res=await fetch(actual,{headers:{Accept:'text/html'}, signal:AbortSignal.timeout(5000)});
    assert.equal(res.status,200);
    assert.match(await res.text(),/<html/i);
    let result;
    try {
      const advertised=new URL(requested);
      assert.equal(advertised.port,String(addr.port),'incorrect port');
      assert.equal(advertised.href,actual,'incorrect host or path');
      const response=await fetch(advertised,{headers:{Accept:'text/html'}, signal:AbortSignal.timeout(5000)});
      assert.equal(response.status,200);
      assert.match(await response.text(),/<html/i);
      result='HTTP 200 HTML';
    } catch(e) {
      result=e.message.split('\n')[0]; process.exitCode=1;
    }
    log(JSON.stringify({host,port,requested,actual,actualStatus:res.status,advertisedResult:result}));
  } finally {
    const closed=once(server,'close');
    server.close();server.closeAllConnections();
    await closed;
  }
}
