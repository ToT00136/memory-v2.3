// Offline boundary experiment only. Never starts a worker or settles a session.
import {createHash} from 'node:crypto';
import {contextPolicy,contextRowsIdle,contextBufferVersion} from '../platform/packages/dsh-social-bridge-plugin/context-policy.mjs';

export function projectBoundary({sessionId,eventSessionId,lastEvent,chatKey,rows,expectedBufferVersion,now,wechat,pendingReply=null,pendingTask=null,delivery=null}={}){
 const out={mode:'offline_boundary_projection',authority:'candidate_only',candidate:false,candidateKey:null,memorySettlement:'not_implemented',reason:'invalid_input'};
 if(typeof sessionId!=='string'||!sessionId||sessionId.length>160||!Number.isFinite(now)||!Array.isArray(rows)||!rows.length||rows.some(row=>!row||typeof row!=='object'||!Number.isFinite(Number(row.timestamp))))return out;
 if(sessionId!==eventSessionId)return {...out,reason:'session_changed'};
 if(lastEvent?.type!=='turn/end'||lastEvent.data?.reason?.kind!=='completed'||!Number.isSafeInteger(lastEvent.seq)||lastEvent.seq<0)return {...out,reason:'no_completed_turn'};
 const turn=lastEvent.data?.turn;
 if(!(typeof turn==='string'&&turn.trim()&&turn.length<=160||Number.isSafeInteger(turn)&&turn>=0))return {...out,reason:'no_completed_turn'};
 let policy;try{policy=contextPolicy(wechat??{},chatKey);}catch{return {...out,reason:'invalid_context_policy'};}
 if(!policy.enabled)return {...out,reason:'context_policy_disabled'};
 if(typeof pendingReply!=='boolean'||typeof pendingTask!=='boolean')return {...out,reason:'pending_status_unknown'};
 if(pendingReply||pendingTask||!contextRowsIdle(rows,policy.idleSeconds,now))return {...out,reason:'busy_or_unconfirmed'};
 if(!/^[a-f0-9]{64}$/u.test(expectedBufferVersion??'')||contextBufferVersion(rows)!==expectedBufferVersion)return {...out,reason:'buffer_changed'};
 const last=rows.at(-1);
 // The existing buffer alone does not bind a sent row to a DSH turn. This
 // experiment requires an explicit test-side correlation, not a guessed link.
 const messageId=last?.message_id,knownMessage=typeof messageId==='string'&&messageId.trim()&&messageId.length<=256||Number.isSafeInteger(messageId)&&messageId>=0;
 if(!knownMessage||last?.outgoing!==true||last.delivery_status!=='confirmed'||!delivery||delivery.status!=='confirmed'||delivery.sessionId!==sessionId||delivery.turnId!==turn||delivery.messageId!==messageId)return {...out,reason:'delivery_unconfirmed'};
 // This key names one observed boundary candidate. It is not a durable
 // settlement key, journal job ID, authorization or cross-restart checkpoint.
 const candidateKey=createHash('sha256').update(JSON.stringify([sessionId,lastEvent.seq,expectedBufferVersion])).digest('hex');
 return {...out,candidate:true,candidateKey,reason:'idle_completed_turn_candidate'};
}

export {contextBufferVersion};
