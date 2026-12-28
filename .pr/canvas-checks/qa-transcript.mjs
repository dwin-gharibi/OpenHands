import {chromium} from '/tmp/rea/node_modules/playwright-core/index.mjs';
import {execFileSync} from 'node:child_process';
import {readFileSync,mkdtempSync,writeFileSync} from 'node:fs';
import {stripTypeScriptTypes} from 'node:module';
import assert from 'node:assert/strict';
import {startStaticServer, parseArgs} from './scripts/static-server.mjs';
const run=process.argv[2];
const timezone=process.argv[3]||'America/Los_Angeles';
const stem='/tmp/tx-'+run+'-'+timezone.split('/').pop();
const port='36743',dir='/tmp/oh/release/package/build';
const url='http://127.0.0.1:'+port;
const id='a1000000-0000-0000-0000-000000000001';
const conversation={id,title:'Verify transcript timestamps',created_at:'2026-06-01T12:00:00Z',updated_at:'2026-06-01T12:02:00Z',execution_status:'idle',workspace:{working_dir:'/workspace/project'},tags:{},selected_repository:null,selected_branch:null,git_provider:null};
function event(id,timestamp,role,text){
  return {id,kind:'MessageEvent',timestamp,source:role==='user'?'user':'agent',llm_message:{role,content:[{type:'text',text}]},activated_skills:[],extended_content:[]}
}
const events=[
  event('e1000000-0000-0000-0000-000000000003','2026-06-01T14:02:00+02:00','user','Verify the explicit offset.'),
  event('e1000000-0000-0000-0000-000000000002','2026-06-01T12:01:00Z','assistant','Yes, it arrived at noon.'),
  event('e1000000-0000-0000-0000-000000000001','2026-06-01T12:00:00','user','Did the report arrive at noon?')
];
writeFileSync(stem+'-fixture.json',JSON.stringify(events,null,2));
console.log('Browser timezone',timezone,'event timestamps',events.map(e=>e.timestamp));
const server=await startStaticServer(parseArgs(['--dir',dir,'--port',port,'--host','127.0.0.1']));
const browser=await chromium.launch({executablePath:'/usr/bin/chromium-headless-shell',args:['--disable-gpu','--disable-dev-shm-usage','--no-sandbox','--renderer-process-limit=1']});
const requests=[];
try {
  const page=await browser.newPage({timezoneId:timezone,viewport:{width:1210,height:820}});
  page.on('pageerror',err=>console.log('pageerror',err.message.slice(0,160)));
  page.on('console',m=>{if(m.type()==='error')console.log("error",m.text().slice(0,140))});
  page.setDefaultTimeout(14000);
  await page.addInitScript(()=>{
    localStorage.setItem("analytics-consent","false");
    localStorage.setItem("openhands-telemetry-consent","denied");
    localStorage.setItem("openhands-telemetry-first-use","true");
    localStorage.setItem("openhands-onboarded","1");
    localStorage.setItem("openhands-backends",JSON.stringify([{id:"local-test",name:"Local",host:window.location.origin,kind:"local",apiKey:"test-only"}]));
    localStorage.setItem("openhands-active-backend",JSON.stringify({backendId:"local-test"}));
  });
  await page.routeWebSocket('**/*',ws=>{ws.onMessage(()=>{});});
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url()),p=u.pathname;
    if(u.origin!==url)return r.abort();
    if(run==='after'&&p==='/assets/conversation-BZtmG2OD.js'){
      const original=readFileSync(dir+p,'utf8');
      const baseline='Zl=e=>{let t=new Date(e);return Number.isNaN(t.getTime())?e:t.toISOString()}';
      assert.equal(original.split(baseline).length,2);
      const helpers=readFileSync('src/utils/format-event-timestamp.ts','utf8');
      const formatter=readFileSync('src/utils/transcript-export/index.ts','utf8');
      const parse=helpers.slice(helpers.indexOf("export function parseEventTimestamp"),helpers.indexOf("export function formatEventTimestamp")).replace(/^export /,'');
      const render=formatter.slice(formatter.indexOf('const formatTimestamp ='),formatter.indexOf('const escapeHtml ='));
      const js=stripTypeScriptTypes(parse+'\n'+render);
      const body=original.replace(baseline,()=>'Zl=(()=>{'+js+';return formatTimestamp})()');
      console.log('using checkout parseEventTimestamp and formatTimestamp',js);
      return r.fulfill({contentType:'application/javascript',body});
    }
    if(!/^\/(api\/|health|server_info|alive|ready)/.test(p))return r.continue();
    console.log(r.request().method(),p);
    let json={items:[],results:[],next_page_id:null,profiles:[],organizations:[]};
    if(p==='/server_info')json={version:'1.73.1',uptime:1,capabilities:[],usable_tools:[],agents:['CodeActAgent'],default_agent:'CodeActAgent',models:[],security_analyzers:[]};
    else if(p.endsWith('/settings/experimental'))json=[];
    else if(p.endsWith('/settings'))json={analytics_consent:false,provider_tokens_set:{},llm_model:'test/model'};
    else if(p.endsWith('/workspaces'))json={workspaces:[],workspaceParents:[]};
    else if(p.endsWith('/web-client/config'))json={feature_flags:{},oauth_client_id:null};
    else if(p.endsWith('/sdk-version'))json={sdk_version:'1.73.1'};
    else if(p.endsWith('/health')||p==='/alive'||p==='/ready')json={status:'ok'};
    else if(p.endsWith('/llm/models'))json={models:[]};
    else if(p.endsWith('/profiles')||p.endsWith('/meta-profiles')||p.endsWith('/agent-profiles'))json={profiles:[],meta_profiles:[],active_profile:null};
    else if(p.endsWith('/conversations/'+id)||p.endsWith('/conversations/'+id.replaceAll('-','')))json=conversation;
    else if(p.endsWith('/conversations'))json=[conversation];
    else if(p.endsWith('/settings/secrets'))json={secrets:[]};
    else if(p.endsWith('/api/automation/v1')) json={automations:[],total:0};
    else if(p.endsWith('/capabilities')) json={features:[],repoProviders:['gitlab'],eventSources:[],agents:[],triggers:[],actions:[]};
    else if(p.endsWith('/conversations/search'))json={items:[conversation],next_page_id:null};
    else if(p.endsWith('/events/search'))json={items:events,next_page_id:null};
    else if(p.endsWith('/events/count'))json=events.length;
    else if(p.endsWith('/changes')||p.endsWith('/commits'))json=[];
    else if(/secrets|plugins|mcp|skills|agents|extensions/.test(p))json=[];
    return r.fulfill({json});
  });
  await page.goto(url+'/conversations/'+id,{waitUntil:'domcontentloaded',timeout:45000});
  const banner=page.getByTestId("confirm-telemetry-preferences");
  const name=page.getByTestId('conversation-name');
  await page.getByTestId('conversation-name-title').filter({hasText:conversation.title}).waitFor({timeout:37000});
  await banner.waitFor({timeout:6500}).catch(()=>{});
  if(await banner.isVisible()){
    await page.getByRole('checkbox').first().uncheck({timeout:3500}).catch(()=>{});
    await banner.click({timeout:7000});
    await banner.waitFor({state:'hidden',timeout:4500}).catch(()=>{});
  }
  console.log('Clock',await page.evaluate(()=>Intl.DateTimeFormat().resolvedOptions().timeZone));
  console.log('Body',(await page.locator('body').innerText()).slice(-660));
  await page.screenshot({path:stem+'-conversation.png'});
  const results=[];
  for (const fmt of ['markdown','html']){
    await name.getByRole('button').last().click();
    await page.getByTestId('export-transcript-button').click();
    const modal=page.getByTestId('transcript-export-modal');
    await modal.waitFor();
    await modal.locator('input[type="radio"][value="'+fmt+'"]').check();
    const timebox=modal.locator('input[type="checkbox"]').last();
    assert.ok(await timebox.isChecked(),'Include timestamps checked');
    await page.screenshot({path:stem+'-'+fmt+'.png'});
    const [download]=await Promise.all([page.waitForEvent('download',{timeout:15000}),page.getByTestId('confirm-transcript-export').click()]);
    const dst=stem+(fmt==='markdown'?'.md':'.html');
    await download.saveAs(dst);
    const rendered=readFileSync(dst,'utf8');
    const timestamps=fmt==='markdown'?[...rendered.matchAll(/<sub>(.*?)<\/sub>/g)].map(v=>v[1]):[...rendered.matchAll(/<time datetime="([^"]+)"/g)].map(v=>v[1]);
    console.log(fmt,'filename',download.suggestedFilename(),'timestamps',timestamps);
    for(const ev of events)assert.ok(rendered.includes(ev.llm_message.content[0].text));
    results.push({fmt,timestamps});
    await modal.waitFor({state:'hidden'});
  }
  writeFileSync(stem+'-result.json',JSON.stringify(results,null,2));
  const expected=run==='before'&&timezone==='America/Los_Angeles'?'2026-06-01T19:00:00.000Z':'2026-06-01T12:00:00.000Z';
  for(const {timestamps} of results)assert.deepEqual(timestamps,[expected,'2026-06-01T12:01:00.000Z','2026-06-01T12:02:00.000Z']);
  console.log('Verified both downloads');
}finally{await browser.close();server.close();server.closeAllConnections()}
