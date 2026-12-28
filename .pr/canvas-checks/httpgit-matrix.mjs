import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
const source=readFileSync("src/utils/utils.ts","utf8");
const subset=source.slice(source.indexOf("export const getGitProviderBaseUrl"),source.indexOf("export const getGitCommitPrompt"));
const {constructRepositoryUrl,constructBranchUrl,constructPullRequestUrl} = await import("data:text/javascript,"+encodeURIComponent(stripTypeScriptTypes(subset)));
let failed=0;
for(const [host,base] of [[
"http-gitlab.example.com:8443","https://http-gitlab.example.com:8443"],["https-gitlab.example.com","https://https-gitlab.example.com"],["HTTPS://git.example.com:8443","HTTPS://git.example.com:8443"],["http://git.example.com:8080","http://git.example.com:8080"],["https://git.example.com/group","https://git.example.com/group"],["git.example.com:8443","https://git.example.com:8443"],[undefined,"https://gitlab.com"]]) {
 const provider="gitlab", repo="acme/tools";
 for(const [href,end] of [[constructRepositoryUrl(provider,repo,host),""],[constructBranchUrl(provider,repo,"release",host),"/-/tree/release"],[constructPullRequestUrl(8,provider,repo,host),"/-/merge_requests/8"]]) {
  let ok=href===base+"/"+repo+end; if(!ok)failed++;
  console.log(ok?"PASS":"FAIL",String(host),"=>",href)
 }
}
console.log("21 cases,",failed,"failures");process.exitCode=failed?1:0
