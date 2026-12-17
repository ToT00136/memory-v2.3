import crypto from 'node:crypto';
const HEX=/^[a-f0-9]{64}$/i;
const GROUP=/^wechat:group:([0-9]+)$/;
const PRIVATE=/^wechat:private:([0-9]+)$/;
const BAD=/^(?:\s*|\[?(?:图片|表情|语音|视频|文件|拍一拍|pat|image|audio|video|file)\]?\s*)$/i;
const clean=(v,n=500)=>Array.from(String(v??'').replace(/[\r\n\t]/g,' ').replace(/[<>]/g,'').replace(/\s+/g,' ').trim()).slice(0,n).join('');
// Once a transport Number has lost precision its original ID is unknowable.
// Exact strings and BigInts can be hashed without passing through Number.
const transportId=value=>typeof value==='string'?value:(typeof value==='number'&&Number.isSafeInteger(value)||typeof value==='bigint')?String(value):'';
export const canonicalSourceId=value=>typeof value==='string'&&HEX.test(value)?value.toLowerCase():value;
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
export function boundedSource(text,{limit=1200,originalLength,sourceStart=0,truncated=false,anchorDate,originalText}={}){
 const points=Array.from(String(text??'')),kept=points.slice(0,Math.max(0,Math.min(1200,Number(limit)||1200))).join('');
 const start=Number.isSafeInteger(sourceStart)&&sourceStart>=0?sourceStart:0;
 const length=Number.isSafeInteger(originalLength)&&originalLength>=start+points.length?originalLength:start+points.length;
 return {...(typeof originalText==='string'?{originalText}:!truncated&&start===0&&length===points.length?{originalText:String(text??'')}:{}),sourceText:kept,originalLength:length,sourceStart:start,truncated:truncated===true||points.length>Array.from(kept).length||length>start+Array.from(kept).length,...(typeof anchorDate==='string'?{anchorDate}:{})};
}
export function memoryObservations(key,rows,{includeSourceText=false,sourceMaxChars=1200}={}){
 if(typeof key!=='string')return [];
 const group=GROUP.exec(key),priv=PRIVATE.exec(key);if((!group&&!priv)||!Array.isArray(rows))return [];
 const out=[];let total=0;
 for(const r of rows){
  if(!r||r.outgoing||r.self||r.is_self||r.forwardedRecord||r.forwarded_record||r.interaction==='pat'||r.interaction==='quote'||r.interaction==='reply'||r.quoteReply||r.is_quote||r.is_reply||r.quoted||r.reply_to||r.kind==='image'||r.kind==='audio'||r.kind==='video'||r.kind==='file')continue;
  const senderId=transportId(r.sender_id);if(!senderId||senderId===transportId(r.self_id))continue;
  let subjectId;
  if(group){if(typeof r.sender_key!=='string'||!HEX.test(r.sender_key))continue;subjectId=r.sender_key.toLowerCase();}
  else{if(senderId!==priv[1])continue;subjectId=hash('private\0'+key+'\0'+senderId);}
  const text=clean(r.text,1000),messageId=transportId(r.message_id??r.id);
  if(!text||BAD.test(text)||!messageId||/[\uFFFC]/.test(text))continue;
  const sourceId=hash(key+'\0'+subjectId+'\0'+messageId),rawAt=r.timestamp??r.created_at??r.time;let at=typeof rawAt==='number'?(rawAt<100000000000?rawAt*1000:rawAt):Date.parse(rawAt);const timeUnknown=!Number.isFinite(at);if(timeUnknown)at=Date.now();
  at=Math.floor(at);if(at<=0||at>Date.now()+60000)continue;
  total+=text.length;if(total>8000||out.length>=20)break;
  const observation={role:'user',subjectId,subject:clean(r.sender_name??senderId,80)||senderId,sourceId,text,at,...(timeUnknown?{timeUnknown:true}:{})};
  // Keep source text separate from the normalized extraction text. The memory
  // store will persist it only if an accepted fact links this exact source ID.
  if(includeSourceText&&typeof r.text==='string')Object.assign(observation,boundedSource(r.text,{limit:sourceMaxChars}));
  out.push(observation);
 }
 return out;
}
