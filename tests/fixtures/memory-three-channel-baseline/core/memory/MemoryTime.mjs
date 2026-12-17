 // Calendar text is a presentation of observedAt only; it is never an inferred
 // time at which an event occurred.
const dateParts=(at,timeZone)=>{
 const time=typeof at==='number'?at:typeof at==='string'?Date.parse(at):Number(at);if(!Number.isFinite(time)||time<=0)return null;
 const values=Object.fromEntries(new Intl.DateTimeFormat('en-GB',{timeZone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(time)).filter(p=>p.type!=='literal').map(p=>[p.type,Number(p.value)]));
 return {...values,ordinal:Math.floor(Date.UTC(values.year,values.month-1,values.day)/86400000)};
};
export function resolveMemoryTimeZone(value='Europe/London'){
 const zone=typeof value==='string'?value:'';
 try{new Intl.DateTimeFormat('en-GB',{timeZone:zone}).format(new Date());return zone;}
 catch{try{return Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC';}catch{return 'UTC';}}
}
export function formatCurrentMemoryTime(now=Date.now(),timeZone='Europe/London'){
 const zone=resolveMemoryTimeZone(timeZone),t=typeof now==='number'?now:typeof now==='string'?Date.parse(now):Number(now);if(!Number.isFinite(t))return null;
 const p=dateParts(t,zone);if(!p)return null;
 const hh=String(p.hour).padStart(2,'0'),mm=String(p.minute).padStart(2,'0');
 const localDate=String(p.year)+'-'+String(p.month).padStart(2,'0')+'-'+String(p.day).padStart(2,'0');
 const localTime=hh+':'+mm;
 return {timeZone:zone,observedAt:Math.floor(t),localDate,localTime,text:localDate+' '+localTime+' ('+zone+')'};
}
export function formatObservedMemoryTime(observedAt,now=Date.now(),timeZone='Europe/London'){
 const zone=resolveMemoryTimeZone(timeZone);let then,current;
 try{then=dateParts(observedAt,zone);current=dateParts(now,zone);}catch{return '观察时间不明';}
 if(!then||!current)return '观察时间不明';
 const delta=Math.max(0,current.ordinal-then.ordinal),calendar=String(then.year)+'-'+String(then.month).padStart(2,'0')+'-'+String(then.day).padStart(2,'0');
 if(delta===0)return '今天';
 if(delta===1)return '昨天';
 if(delta<7)return String(delta)+'天前';
 if(delta<14)return '上周';
 if(delta<30)return String(Math.floor(delta/7))+'周前';
 if(then.year===current.year)return then.month+'月'+then.day+'日';
 return calendar;
}
