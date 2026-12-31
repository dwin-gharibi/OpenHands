import {chromium} from "/w/oh/node_modules/@playwright/test/index.mjs";import fs from "node:fs";
const [,,label,port]=process.argv;const O=`http://localhost:${port}`,out=`/w/shots/${label}`;fs.mkdirSync(out,{recursive:true});
const b=await chromium.launch({args:["--no-sandbox"]});
const c=await b.newContext({viewport:{width:1280,height:860},timezoneId:"UTC"});const p=await c.newPage();p.setDefaultTimeout(9000);
await p.addInitScript(()=>{const L=localStorage,s=(k,v)=>L.getItem(k)??L.setItem(k,v);s("analytics-consent","false");s("openhands-telemetry-consent","denied");s("openhands-telemetry-first-use","true");s("openhands-onboarded","1");
s("openhands-backends",JSON.stringify([{id:"cloud-1",name:"Cloud",host:"https://cloud.example.test",apiKey:"fixture",kind:"cloud"}]));s("openhands-active-backend",JSON.stringify({backendId:"cloud-1",orgId:"org-a"}));
window.__req=[];const json=(o,st=200)=>new Response(JSON.stringify(o),{status:st,headers:{"content-type":"application/json"}});
const repo=(org,n)=>({id:`${org}-${n}`,full_name:`${org==="org-a"?"alpha":"beta"}/${n}`,git_provider:"github",is_public:true,main_branch:"main"});
const answer=(path,org)=>{const u=new URL(path,"https://cloud.example.test");
if(u.pathname==="/api/organizations")return json({items:[{id:"org-a",name:"Alpha",is_personal:false},{id:"org-b",name:"Beta",is_personal:false}],current_org_id:"org-a"});
if(/^\/api\/organizations\/[^/]+\/me$/.test(u.pathname))return json({org_id:u.pathname.split("/")[3],user_id:"user-1",role:"owner",status:"active"});
if(u.pathname==="/api/keys/current")return json({id:"k",name:"k",org_id:null,user_id:"user-1",auth_type:"api_key"});
if(u.pathname==="/api/v1/git/repositories/search"){const q=u.searchParams.get("query")||"";window.__req.push({org,query:q});return json({items:["app-web","app-api","docs"].filter(n=>n.includes(q)).map(n=>repo(org,n)),next_page_id:null})}
if(u.pathname==="/api/v1/settings")return json({llm_model:"openhands/claude-haiku-4-5-20251001",llm_base_url:"",llm_api_key:null,llm_api_key_set:true,agent:"CodeActAgent",language:"en",user_consents_to_analytics:false,provider_tokens_set:{github:""}});
if(/\/profiles$/.test(u.pathname))return json({profiles:[{name:"mock",model:"openai/gpt-4o",base_url:null,api_key_set:true}],active_profile:"mock"});if(/meta-profiles$/.test(u.pathname))return json({profiles:[],meta_profiles:[],active_profile:null});if(/agent-profiles$/.test(u.pathname))return json({profiles:[],active_agent_profile_id:null});if(u.pathname==="/api/authenticate")return json({ok:true});if(/search|list/.test(u.pathname))return json({items:[],next_page_id:null});(window.__miss=window.__miss||[]).push(path);return json({})};
const F=window.fetch;window.fetch=async(i,n)=>{const u=typeof i==="string"||i instanceof URL?String(i):i.url;const h=new Headers(n?.headers||(i instanceof Request?i.headers:undefined));
if(u.startsWith("https://cloud.example.test"))return answer(u,h.get("X-Org-Id"));
if(/\/api\/cloud-proxy/.test(u)){const e=JSON.parse(n?.body||await i.clone().text());return answer(e.path,(e.headers||{})["X-Org-Id"]||h.get("X-Org-Id"))}return F(i,n)}});
const er=[];p.on("console",m=>m.type()==="error"&&er.push(m.text().slice(0,600)));p.on("pageerror",e=>er.push((e.stack||String(e)).slice(0,500)));
const search=async n=>{await p.getByTestId("conversation-panel-new-thread-picker").first().click();const m=p.getByTestId("conversation-panel-new-thread-popover");const i=m.locator("input").first();await i.fill("app");await p.waitForTimeout(1500);await p.screenshot({path:`${out}/repos-${n}.png`});const r=(await m.innerText()).match(/\b(alpha|beta)\/[\w-]+/g);await p.keyboard.press("Escape");return r};
try{await p.goto(O+"/");const x=p.getByTestId("confirm-telemetry-preferences");if(await x.waitFor({timeout:20000}).then(()=>1,()=>0)){await p.getByRole("checkbox",{name:/anonymous/}).uncheck();await x.click()}await p.waitForTimeout(1500);await p.screenshot({path:out+"/repos-start.png"});
console.log("ids",JSON.stringify(await p.evaluate(()=>[...document.querySelectorAll("[data-testid]")].map(e=>e.dataset.testid).filter(t=>/new|thread|backend|cloud|repo/.test(t)))));
const first=await search("1");await p.getByTestId("backend-selector").click();await p.getByText("Beta",{exact:true}).last().click();await p.waitForTimeout(3500);const second=await search("2");
console.log(label,JSON.stringify({first,second,requests:(await p.evaluate(()=>window.__req)).filter(r=>r.query),active:await p.evaluate(()=>localStorage.getItem("openhands-active-backend"))}))}
catch(e){await p.screenshot({path:out+"/repos-error.png"}).catch(()=>{});console.log(label,"ERR",String(e).slice(0,500),er.slice(0,3),JSON.stringify(await p.evaluate(()=>window.__miss)))}
await b.close();
