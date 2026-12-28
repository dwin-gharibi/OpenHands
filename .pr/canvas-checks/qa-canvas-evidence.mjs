import {chromium} from '/tmp/rea/node_modules/playwright-core/index.mjs';
import {readFileSync} from 'node:fs';
const [run,fixture='https']=process.argv.slice(2),stem='/tmp/gitlinks-app-'+run+'-'+fixture;
const data=JSON.parse(readFileSync(stem+'.json','utf8'));
const png=readFileSync(stem+'.png').toString('base64');
const browser=await chromium.launch({executablePath:'/usr/bin/chromium-headless-shell',args:['--no-sandbox','--disable-gpu','--disable-dev-shm-usage']});
try{
  const page=await browser.newPage({viewport:{width:1100,height:450},deviceScaleFactor:1});
  await page.setContent('<!doctype html><meta charset="utf-8"><style>body{background:#101318;color:#eef3fa;font:16px Arial,sans-serif;margin:0}section{padding:24px 30px}h1{font-size:24px;margin:0 0 6px}p{margin:8px 0 14px;color:#b4c1d4}b{display:inline-block;color:#bad2eb;width:188px;font-size:14px}code{font:14px monospace;color:#f0f4fb}.row{margin:7px 0;display:grid;grid-template-columns:188px 1fr}.row:last-of-type code{font:13px monospace}img{display:block;width:1100px;border-top:1px solid #657284}mark{border-radius:4px;padding:3px 8px;margin-right:10px;color:white;font:18px Arial,sans-serif;font-weight:bold}small{color:#adbed1;font-size:14px}hr{height:1px;border:none;background:#3a4551;margin:12px 0}</style><section></section><img/>');
  await page.evaluate(({run,data,png})=>{
    const root=document.querySelector('section');
    function child(tag,text,parent=root){const e=document.createElement(tag);e.textContent=text;parent.append(e);return e}
    const h=child('h1','');
    const correct=data.links.every(s=>s.startsWith(data.configured+'/'))&&data.requests.every(s=>s.startsWith(data.configured+'/'));
    const mark=child('mark',run==='before'?'BEFORE':'AFTER',h);
    mark.style.background=correct?'#0e724f':'#ad402d';
    child('span','GitLab links on a local workspace',h);
    child('p',data.scope+'  ·  Chromium 156  ·  Test backend  ·  GitLab traffic intercepted');
    function row(key,value){const e=child('div','');e.className='row';child('b',key,e);child('code',value,e)}
    row('GITLAB_HOST',data.configured);
    row('Git remote',data.remote);
    child('hr','');
    for(const [key,val] of data.rows)row(key,val);
    row('Merge request URL',data.requests.find(s=>s.includes('merge_requests')));
    child('hr','');
    child('small','Browser verification • Values above come from rendered href attributes and the intercepted API request. The screenshot below is unmodified.');
    document.querySelector('img').src='data:image/png;base64,'+png;
  },{run,data,png});
  await page.locator('img').evaluate(im=>im.decode());
  await page.screenshot({path:stem+'-evidence.png',fullPage:true});
}finally{await browser.close()}
