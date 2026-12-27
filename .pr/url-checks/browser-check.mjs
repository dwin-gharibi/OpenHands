import { chromium } from 'playwright';
import { readFileSync } from 'node:fs';
import {startStaticServer,parseArgs} from './scripts/static-server.mjs';
import {stripTypeScriptTypes} from 'node:module';
import assert from 'node:assert/strict';

const [tag,mode='repo',dir='/tmp/release/package/build']=process.argv.slice(2);
const parser=stripTypeScriptTypes(readFileSync('src/utils/parse-git-remote-url.ts','utf8').replace('import { Provider } from "#/types/settings";','')) + '\nexport {parseGitRemoteUrl as t};';
const host=mode==='ipv6'?'::1':'127.0.0.1';
const lines=[],log=console.log;
console.log=(...args)=>lines.push(args.join(' '));
const server=await startStaticServer(parseArgs(['--dir',dir,'--port',mode==='repo'?'34809':'0','--host',host]));
console.log=log;
const actual='http://'+(host==='::1'?'[::1]':host)+':'+server.address().port+'/';
const advertised=lines.find(l=>l.includes('listening on ')).split('listening on ')[1];
log({actual,advertised});
const remote='ssh://git@ssh.github.com:443/OpenHands/OpenHands.git';
const status={enabled:true,repo_url:remote,branch:'main',path:'automations',encryption_enabled:false,interval_seconds:0,last_synced_commit:null,last_synced_at:null,last_error:null,last_error_at:null,dirty_count:0};
const browser=await chromium.launch();
try {
 const page=await browser.newPage({viewport:{width:1260,height:830}, deviceScaleFactor:1});
 page.on('pageerror',err=>log('browser error',err.message.slice(0,125)));
 const calls=new Set();
 let sourceUsed=false;
 await page.route('**/*',async route=>{
  const url=new URL(route.request().url()), path=url.pathname;
  if (url.origin!==new URL(actual).origin && !(url.hostname==='127.0.0.1' && url.port==='0')) return route.abort();
  if (mode==='repo' && path.includes('/assets/parse-git-remote-url-')){
   sourceUsed=true;
   return route.fulfill({contentType:'application/javascript',body:parser});
  }
  if (/^\/(api\/|health|server_info|alive|ready)/.test(path)) {
    calls.add(path);
    let json={};
    if(path==='/server_info')json={version:'1.73.1',uptime:1,idle_time:0,capabilities:[],usable_tools:[],agents:['CodeActAgent'],default_agent:'CodeActAgent',models:[],security_analyzers:[]};
    else if(path==='/api/settings/experimental')json=[];
    else if(path==='/api/profiles')json={profiles:[],active_profile:null};
    else if(path==='/api/meta-profiles')json={meta_profiles:[],active_meta_profile:null};
    else if(path==='/api/agent-profiles')json={profiles:[],active_agent_profile_id:null};
    else if(path==='/api/workspaces')json={workspaces:[],workspaceParents:[]};
    else if(path==='/api/llm/models')json={models:[]};
    else if(path==='/api/llm/models/verified')json={models:{}};
    else if(path==='/api/settings')json={analytics_consent:false};
    else if(path.endsWith('/git-sync/status'))json=status;
    else if(/health|alive|ready/.test(path))json={status:'ok'};
    else if(/conversations|events|repositories/.test(path))json={items:[],next_page_id:null};
    else if(/models|providers|plugins|extensions|secrets|profiles|skills|agents/.test(path))json=[];
    return route.fulfill({json});
  }
  return route.continue();
 });
 if (mode==='repo') await page.addInitScript(()=>{
  localStorage.setItem('analytics-consent','false');
  localStorage.setItem('openhands-telemetry-consent','denied');
  localStorage.setItem('openhands-telemetry-first-use','true');
  localStorage.setItem('openhands-onboarded','1');
  localStorage.setItem('openhands-backends',JSON.stringify([{id:'default-local',name:'Local',host:window.location.origin,apiKey:'',kind:'local'}]));
  localStorage.setItem('openhands-active-backend',JSON.stringify({backendId:'default-local',orgId:null}));
 });
 let result='';
 if(mode==='repo'){
   await page.goto(actual+'automations/git-sync',{waitUntil:'domcontentloaded'});
   const link=page.getByTestId('git-sync-repo-link');
   await link.waitFor({timeout:13500}).catch(()=>{});
   log([...calls].join(' '),page.url(),(await page.locator('body').innerText()).slice(0,420));
   await page.getByTestId('confirm-telemetry-preferences').click({timeout:900}).catch(()=>{});
   if(await link.count()) {
     await link.hover({timeout:2200}).catch(()=>{});
     const name=await link.innerText();
     const href=await link.getAttribute('href');
     log({sourceUsed,href,name});
     result='Inspected link    '+href;
     assert.equal(sourceUsed,true);
     assert.equal(name,remote);
     if(href!=='https://github.com/OpenHands/OpenHands')process.exitCode=1;
   } else process.exitCode=2;
 } else {
    let err;
    try {
     const resp=await page.goto(advertised,{waitUntil:'domcontentloaded',timeout:10000});
     assert.equal(resp.status(),200);
     assert.equal(page.url(),actual);
     result='Advertised URL    '+advertised+'    HTTP '+resp.status();
    } catch(e){
      err=e.message.split('\n')[0];
      log(err);
      await page.waitForTimeout(650);
     const resp=await page.goto(actual,{waitUntil:'domcontentloaded'});
      result='Advertised URL    '+advertised+'    '+err+'\nActual listener    '+actual+'    HTTP '+resp.status();
      process.exitCode=1;
    }
    log(result);
    await page.getByText("Add a backend",{exact:true}).first().waitFor({timeout:15000});
    await page.waitForTimeout(400);
 }
 if(result)await page.evaluate(text=>{
   const el=document.createElement('pre');
   el.textContent=text;
   el.style.cssText='position:fixed;z-index:2147483647;bottom:0;left:0;right:0;margin:0;background:#131925;color:#f4f6fa;border-top:1px solid #8292AA;padding:14px 22px;white-space:pre-wrap;font:16px/1.5 monospace;';
   document.body.appendChild(el);
 },result);
 await page.screenshot({path:'/tmp/'+mode+'-'+tag+'.png'});
}finally{
 await browser.close();
 server.close();server.closeAllConnections();
}
