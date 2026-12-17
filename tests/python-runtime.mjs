import fs from 'node:fs';
import path from 'node:path';
import {spawn,spawnSync} from 'node:child_process';

const pointer=path.resolve(import.meta.dirname,'../assets.local.json');
const runtime=process.env.MEMORY_PYTHON || (fs.existsSync(pointer)?JSON.parse(fs.readFileSync(pointer,'utf8')).python:path.resolve(import.meta.dirname,'../runtime/python313/python.exe'));
const utf8Env=options=>({...process.env,...options?.env,PYTHONUTF8:'1',PYTHONIOENCODING:'utf-8'});
function selectPython(){
 if(fs.existsSync(runtime))return runtime;
 const failures=[];
 for(const command of ['python3','python']){
  const probe=spawnSync(command,['-c','import sys; raise SystemExit(sys.version_info.major != 3)'],{encoding:'utf8',windowsHide:true,env:utf8Env()});
  if(probe.status===0)return command;
  failures.push(command+': '+(probe.error?.message||probe.stderr?.trim()||'exit '+probe.status));
 }
 throw Error('Python 3 is required for the test fixtures. Tried '+runtime+', '+failures.join('; '));
}
export const PYTHON=selectPython();
// Select once before the fixture starts. A fixture failure must never cause a
// retry with another interpreter, and the JSON pipes always carry UTF-8.
export const spawnPython=(args,options={})=>spawn(PYTHON,args,{...options,env:utf8Env(options)});
export const spawnPythonSync=(args,options={})=>spawnSync(PYTHON,args,{...options,env:utf8Env(options)});
