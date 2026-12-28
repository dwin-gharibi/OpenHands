import {chromium} from '/tmp/rea/node_modules/playwright-core/index.mjs';
import {execFileSync} from 'node:child_process';
import {readFileSync,mkdtempSync,writeFileSync} from 'node:fs';
import {stripTypeScriptTypes} from 'node:module';
import assert from 'node:assert/strict';
import {startStaticServer, parseArgs} from './scripts/static-server.mjs';
const run=process.argv[2];
const fixture=process.argv[3]||'https';
const port="36742", dir='/tmp/oh/release/package/build';
const url='http://127.0.0.1:'+port;
const id="a1000000-0000-0000-0000-000000000001";
const work=mkdtempSync('/tmp/qa-git-');
const git=(...args)=>execFileSync('git',args,{cwd:work,encoding:'utf8'}).trim();
git('init','-q','-b','main');
git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','--allow-empty','-qm','sample');
const remote=fixture==='prefix'?'https://http-gitlab.example.com:8443/acme/widgets.git':fixture==='https'?'https://gitlab.example.com:8443/acme/widgets.git':'ssh://git@gitlab.example.com:2222/acme/widgets.git';
const configured=fixture==='prefix'?'https://http-gitlab.example.com:8443':fixture==='https'?'https://gitlab.example.com:8443':'http://gitlab.example.com:8080';
git('remote','add','origin',remote);
const conversation={id,title:'Review widget changes',created_at:new Date().toISOString(),updated_at:new Date().toISOString(),execution_status:'idle',workspace:{working_dir:work},tags:{},selected_repository:null,selected_branch:null,git_provider:null};
const src=(path)=>run==='after'?readFileSync(path,'utf8'):execFileSync('git',['show','HEAD:'+path],{encoding:'utf8'});
function piece(s,a,b) { const start=s.indexOf(a),end=s.indexOf(b,start+a.length); if(start<0||end<0)throw Error(a+' or '+b);return s.slice(start,end) }
function released(path) {
  let s=readFileSync(dir+path,'utf8');
  const service=src('src/api/git-provider-items-service.ts');
  const hook=src('src/hooks/query/use-local-git-info.ts');
  const detect=piece(service,'static async detectConfiguredProvider(', '  static async listPullRequests(');
  const probe=piece(hook,'async function probeGitInfo(', '/**');
  s=s.replace(piece(s,'static async detectConfiguredProvider(', 'static async listPullRequests('),()=>
    'static async detectConfiguredProvider(host){const PROVIDER_HOST_SECRET_CANDIDATES=eo,resolveConfiguredBaseUrl=ao;'+stripTypeScriptTypes('class Check{'+detect+'}')+';return Check.detectConfiguredProvider(host)}');
  s=s.replace(piece(s,'async function _o(e,t)','var vo='),()=>
    'async function _o(runner,dir){const GIT_INFO_COMMAND=go,EMPTY_LOCAL_GIT_INFO=ho,parseGitRemoteUrl=rn,GitProviderItemsService=po;'+stripTypeScriptTypes(probe)+';return probeGitInfo(runner,dir)}');
  // Only stand in for network boundaries that would need a configured Agent Server.
  s=s.replace(piece(s,'function mo(e,t,n,r)','var ho='),'function mo(){return async command=>window.gitProbe(command)}');

  console.log("substituted sources",path,run,"mocked git command transport and API endpoints");
  return s;
}
const server=await startStaticServer(parseArgs(['--dir',dir,'--port',port,'--host','127.0.0.1']));
const browser=await chromium.launch({executablePath:'/usr/bin/chromium-headless-shell',args:['--disable-gpu','--disable-dev-shm-usage','--no-sandbox','--renderer-process-limit=1']});
const requests=[];
try {
  const page=await browser.newPage({viewport:{width:1420,height:845}});
  page.on('pageerror',err=>console.log('pageerror',err.message.slice(0,160)));
  page.on('console',m=>{if(m.type()==='error')console.log("error",m.text().slice(0,140))});
  page.setDefaultTimeout(14000);
  await page.exposeFunction('gitProbe',command=>{
      if(!command.includes('git remote get-url origin'))return {exit_code:0,stdout:'',stderr:''};
      console.log("git probe",git('remote','get-url','origin'),git('rev-parse','--abbrev-ref','HEAD'));
      return {exit_code:0,stdout:git('remote','get-url','origin')+'\n'+git('rev-parse','--abbrev-ref','HEAD'),stderr:''};
  });
  await page.addInitScript(host=>{
    window.gitlabHost=host;
    localStorage.setItem("analytics-consent","false");
    localStorage.setItem("openhands-telemetry-consent","denied");
    localStorage.setItem("openhands-telemetry-first-use","true");
    localStorage.setItem("openhands-onboarded","1");
    localStorage.setItem("openhands-backends",JSON.stringify([{id:"local-test",name:"Local",host:window.location.origin,kind:"local",apiKey:"test-only"}]));
    localStorage.setItem("openhands-active-backend",JSON.stringify({backendId:"local-test"}));
  },configured);
  await page.routeWebSocket('**/*',ws=>{ws.onMessage(()=>{});});
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url()),p=u.pathname;
    if(u.hostname==='gitlab.example.com'||u.hostname==='http-gitlab.example.com'){
      requests.push(u.href);
      console.log('intercepted',u.href);
      return r.fulfill({json:[],headers:{'access-control-allow-origin':'*'}});
    }
    if(u.origin!==url)return r.abort();
    if(p==='/assets/utils-CWb667uz.js'&&run==='after'){
      const compiled=readFileSync(dir+p,'utf8');
      const provider=piece(src('src/utils/utils.ts'),'export const getGitProviderBaseUrl', '/**').replace(/^export /,'');
      const body=compiled.replace(piece(compiled,',O=(e,t)=>{if(t&&t.trim()',',k=e=>e==='),()=>',O=(()=>{'+stripTypeScriptTypes(provider)+';return getGitProviderBaseUrl;})()');
      console.log('substituted source src/utils/utils.ts getGitProviderBaseUrl');
      return r.fulfill({contentType:'application/javascript',body});
    }
    if(p==='/assets/conversation-BZtmG2OD.js')return r.fulfill({contentType:'application/javascript',body:released(p)});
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
    else if(p.endsWith('/settings/secrets'))json={secrets:[{name:'GITLAB_HOST'}]};
    else if(p.endsWith('/settings/secrets/GITLAB_HOST'))return r.fulfill({body:configured,contentType:"text/plain"});
    else if(p.endsWith('/api/automation/v1')) json={automations:[],total:0};
    else if(p.endsWith('/capabilities')) json={features:[],repoProviders:['gitlab'],eventSources:[],agents:[],triggers:[],actions:[]};
    else if(p.endsWith('/conversations/search'))json={items:[conversation],next_page_id:null};
    else if(p.endsWith('/events/search'))json={items:[],next_page_id:null};
    else if(p.endsWith('/events/count'))json=0;
    else if(p.endsWith('/changes')||p.endsWith('/commits'))json=[];
    else if(/secrets|plugins|mcp|skills|agents|extensions/.test(p))json=[];
    return r.fulfill({json});
  });
  await page.goto(url+'/conversations/'+id,{waitUntil:'domcontentloaded',timeout:45000});
  const banner=page.getByTestId("confirm-telemetry-preferences");
  await page.locator('a[href*="gitlab.example.com"]').first().waitFor({timeout:28000}).catch(()=>{});
  if (await banner.isVisible()) {
    await page.getByRole('checkbox').first().uncheck({timeout:3000}).catch(()=>{});
    await banner.click({timeout:6500});
    await banner.waitFor({state:'hidden',timeout:4200}).catch(()=>{});
  }
  console.log('body', (await page.locator('body').innerText()).slice(0,950));
  console.log('overview controls',await page.locator('[data-testid*="overview"]').evaluateAll(e=>e.map(x=>x.dataset.testid)));
  const toggle=page.getByTestId('conversation-overview-toggle');
  if(!await page.getByTestId("conversation-overview-git-repo").isVisible()&&await toggle.isVisible())await toggle.click({timeout:2600}).catch(e=>console.log('toggle',e.message.slice(0,550)));
  await page.getByTestId("conversation-overview-git-repo").waitFor({timeout:8000}).catch(()=>{});await page.waitForTimeout(1300);
  const links=await page.locator('a[href*="gitlab.example.com"]').evaluateAll(els=>els.map(a=>a.href));
  console.log('links',links,'requests',requests);
  const rows=await page.locator('a[href*="gitlab.example.com"]').evaluateAll(els=>els.map(a=>[(a.dataset.testid?.startsWith('conversation-overview')?'Overview':'Composer')+(a.href.includes('/-/tree/')?' branch':' repository'),a.href]));
  writeFileSync('/tmp/gitlinks-app-'+run+'-'+fixture+'.json',JSON.stringify({run,remote,configured,links,rows,requests,scope:'Agent Canvas 1.60.0 with checkout sources'},null,2));
  await page.screenshot({path:'/tmp/gitlinks-app-'+run+'-'+fixture+'.png'});
  const expected=run==='after'?configured:'https://gitlab.example.com';
  assert.ok(links.includes(expected+'/acme/widgets')&&links.includes(expected+'/acme/widgets/-/tree/main'));
  assert.ok(requests.some(r=>r.startsWith(expected+'/api/v4/projects/acme%2Fwidgets/merge_requests?')));
}finally{await browser.close();server.close();server.closeAllConnections()}
