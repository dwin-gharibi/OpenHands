import http from "node:http";import fs from "node:fs";import path from "node:path";
const [,,root,port]=process.argv;const cap=JSON.parse(fs.readFileSync("/w/oh/node_modules/@openhands/extensions/tests/fixtures/automations/capabilities.json")).responses.supported.body;
cap.features=[...(cap.features||[]),"automationDrafts","repoUpdate","factories","kvStore"];
let kv={last_run:{value:"2026-12-30",version:1}},store=1;const files={};const log=[];
const T={".js":"text/javascript",".css":"text/css",".html":"text/html",".svg":"image/svg+xml",".json":"application/json",".woff2":"font/woff2",".wasm":"application/wasm"};
http.createServer((q,r)=>{const b=[];q.on("data",c=>b.push(c));q.on("end",()=>{const body=Buffer.concat(b),u=new URL(q.url,"http://x"),p=decodeURIComponent(u.pathname).replace(/^\/__kv/,"/api/automation/v1/kv");
const j=(o,s=200)=>{r.writeHead(s,{"content-type":"application/json"});r.end(JSON.stringify(o))};if(![`localhost:${port}`,`127.0.0.1:${port}`].includes(q.headers.host))return j({detail:"forbidden"},403);
const pr={name:"mock",model:"openai/gpt-4o",base_url:null,api_key_set:true};if(p==="/__profiles")return j({profiles:[pr],active_profile:"mock"});if(p==="/__profile")return j({name:"mock",config:{model:"openai/gpt-4o",api_key:null},api_key_set:true});if(p==="/__cap")return j(cap);if(p==="/__fail")return j({detail:"Service unavailable"},503);if(p==="/__state")return j({kv,store,files,log});
if(p==="/__run"){store++;kv.last_run={value:"2026-12-31 (written by a run)",version:store};return j({ok:1})}
if(p==="/api/automation/v1/kv")return j({keys:Object.keys(kv),count:1,total:1,limit:100,offset:0});
if(p==="/api/automation/v1/kv/batch"){const o=JSON.parse(body);log.push({if_version:o.if_version,store});if(o.if_version!==store)return j({detail:"version conflict"},409);store++;for(const x of o.operations)kv[x.key]={value:x.value,version:store};return j({version:store,results:[]})}
if(p.startsWith("/api/automation/v1/kv/")){const k=p.split("/").pop();return j({key:k,...kv[k],created_at:"2026-12-30T00:00:00Z",updated_at:"2026-12-30T00:00:00Z"})}
if(q.method!=="GET"&&p.includes("upload")){const f=u.searchParams.get("path")||p;files[f]=(files[f]||0)+1;log.push({upload:f,bytes:body.length});return j({success:true})}
if(p.startsWith("/api")||q.method!=="GET"){log.push(q.method+" "+q.url);return j({detail:"nf"},404)}
const base=path.resolve(root);let f=path.resolve(base,"."+p);if(f!==base&&!f.startsWith(base+path.sep))return j({detail:"forbidden"},403);if(!fs.existsSync(f)||fs.statSync(f).isDirectory())f=path.join(root,"index.html");r.writeHead(200,{"content-type":T[path.extname(f)]||"application/octet-stream","service-worker-allowed":"/"});fs.createReadStream(f).pipe(r)})}).listen(+port,"127.0.0.1");
