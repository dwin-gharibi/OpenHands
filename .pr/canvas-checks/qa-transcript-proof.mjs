import {chromium} from '/tmp/rea/node_modules/playwright-core/index.mjs';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const run=process.argv[2],timeZone=process.argv[3]||'America/Los_Angeles';
const stem='/tmp/tx-'+run+'-'+timeZone.split('/').pop();
const txt=ext=>readFileSync(stem+ext,'utf8');
const input=JSON.parse(txt('-fixture.json')).reverse().map(e=>e.timestamp);
const markdown=[...txt('.md').matchAll(/<sub>(.*?)<\/sub>/g)].map(m=>m[1]);
const browser=await chromium.launch({executablePath:'/usr/bin/chromium-headless-shell',args:['--disable-gpu','--disable-dev-shm-usage','--no-sandbox']});
try{
  const page=await browser.newPage({viewport:{width:1024,height:550},timezoneId:timeZone});
  await page.route('**/*',route=>route.abort());
  await page.setContent(txt('.html'));
  const html=await page.locator('time').allTextContents();
  assert.deepEqual(html,markdown);assert.equal(html.length,input.length);
  const shot=await page.screenshot({path:stem+'-rendered.png',fullPage:true});
  await page.setContent('<!doctype html><meta charset="utf8"><style>body{margin:0;font:16px system-ui;color:#1f2937}section{padding:24px 34px;background:#101b2a;color:#eef3ff}h1{font-size:24px;margin:0 0 10px}p{margin:0 0 18px;color:#c0cbdf}table{width:100%;border-collapse:collapse;font:15px monospace}th{font:600 15px system-ui;color:#b7c8e1;text-align:left}td,th{border-bottom:1px solid #334259;padding:7px 10px}b{display:inline-block;color:#fff;border-radius:5px;margin-right:12px;font-size:17px;padding:5px 9px}small{display:block;color:#c0cbdf;margin:18px 0 0}img{display:block;width:1024px}</style><section><h1></h1><p></p><table><thead><tr><th>Event timestamp from fixture</th><th>Markdown download</th><th>HTML download</th></tr></thead><tbody></tbody></table><small>Actual downloaded HTML rendered below. The same conversation includes UTC and explicit offset controls.</small></section><img/>');
  await page.evaluate(({run,timeZone,input,markdown,html,shot})=>{
    const el=(p,name,t)=>{const li=document.createElement(name);li.textContent=t;p.append(li);return li};
    const heading=document.querySelector('h1');
    const color=run==='before'?'#9f4235':'#167355';
    el(heading,'b',run.toUpperCase()).style.background=color;
    el(heading,'span','Conversation transcript exports');
    document.querySelector('p').textContent='Agent Canvas 1.60.0'+(run==='before'?'':' with updated timestamp formatter')+'  ·  Chromium 156  ·  '+timeZone+'  ·  Timestamps enabled';
    for(let i=0;i<input.length;i++){
      const row=el(document.querySelector('tbody'),'tr','');
      el(row,'td',input[i]);el(row,'td',markdown[i]);el(row,'td',html[i]);
      if(i===0)row.style.background=color;
    }
    document.querySelector('img').src='data:image/png;base64,'+shot;
  },{run,timeZone,input,markdown,html,shot:shot.toString('base64')});
  await page.locator('img').evaluate(img=>img.decode());
  await page.screenshot({path:stem+'-evidence.png',fullPage:true});
}finally{await browser.close()}
