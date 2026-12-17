"""Ephemeral consistency bindings. Digests never grant identity permissions.
Managed providers must expose selection_revision(account=, chat=): a monotonic
integer changed atomically with every selection/policy change (including ABA).
No request fields are forwarded to that provider, no tables or credentials added.
"""
import hashlib,json,secrets
from core.memory.IdentityConstitution import IdentityConstitution,IdentityDenied,installed,guard
NEEDS=('study_language','diet_preference','hobby','reply_style')
def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def physical_binding(account,chat,subjects,need):return digest(['resident_scope_v2',account,chat,sorted(set(subjects)),need])
def capture(store,body,namespace=None):
    physical=body['accountScope'].lower();chat=body['chatKey'];db=store._db
    row=None
    if installed(db):
        identity=IdentityConstitution(store)
        supplied=identity.by_namespace(physical,chat)
        if supplied:physical=supplied['account']
        if db.execute('SELECT 1 FROM identity_instances WHERE account=? AND chat=?',(physical,chat)).fetchone():
            provider=getattr(store,'trusted_identity',None);stamp=getattr(provider,'selection_revision',None)
            if not callable(stamp):raise IdentityDenied('trusted_identity_snapshot_required')
            before=stamp(account=physical,chat=chat)
            if type(before) is not int or before<0:raise IdentityDenied('invalid_identity_selection_revision')
            principal=identity.principal(physical,chat,'memory.use')
            row=identity.instance(physical,chat,principal.logical_id);identity.owns(row,principal)
            after=stamp(account=physical,chat=chat)
            if before!=after:raise IdentityDenied('identity_changed_during_read')
            namespace0=row['namespace'];guard(store,namespace0,chat,'read')
            material=['resident_identity_v2',physical,chat,namespace0,row['logical_id'],row['owner_id'],row['revision'],row['state'],before]
        else:namespace0=physical;material=['resident_identity_v2',physical,chat,'unmanaged']
    else:namespace0=physical;material=['resident_identity_v2',physical,chat,'unmanaged']
    if namespace is not None and namespace0!=namespace:raise IdentityDenied('identity_changed_during_read')
    generations=[tuple(x) for x in db.execute('SELECT account,generation FROM scopes WHERE chat=? AND account IN (?,?) ORDER BY account',(chat,physical,namespace0))]
    return {'physical':physical,'namespace':namespace0,'chat':chat,'identityBinding':digest(material),'generations':generations,'generation':max((x[1] for x in generations),default=0),'managed':row is not None}
def same(left,right):return left==right
def bindings(store,snapshot,subjects,audit=None):
    if len(subjects)!=1:return {}
    from core.memory.ResidentSourceProof import audit_profile_scope
    db=store._db;ns=snapshot['namespace'];chat=snapshot['chat'];sid=subjects[0]
    audit=audit if audit is not None else audit_profile_scope(db,ns,chat,sid,revocation_accounts=(ns,snapshot['physical']))
    if not audit['ok']:return {}
    records=[]
    for mid,record in sorted(audit['records'].items()):
        row=db.execute('SELECT * FROM memories WHERE id=? AND account=? AND chat=? AND subject_id=?',(mid,ns,chat,sid)).fetchone()
        info=store._memory_metadata(row,ns,chat)
        records.append([info,record['claim'],[dict(s) for s in record['sources']]])
    epoch=getattr(store,'_resident_epoch',None)
    if epoch is None:epoch=store._resident_epoch=secrets.token_hex(32)
    revision=digest(['resident_admission_v2',snapshot,records])
    return {need:{'version':2,'needKey':need,'physicalScopeBinding':physical_binding(snapshot['physical'],chat,subjects,need),'identityBinding':snapshot['identityBinding'],'managed':snapshot['managed'],'storeEpoch':epoch,'revision':revision} for need in NEEDS}
def confirm(store,body,snapshot):
    # The provider's monotonic token detects selection ABA; a new SQLite read
    # also detects canonical lifecycle/revision changes after snapshot commit.
    db=store._db;db.execute('BEGIN')
    try:current=capture(store,body,snapshot['namespace']);db.commit()
    except Exception:db.rollback();raise
    if not same(snapshot,current):raise IdentityDenied('identity_changed_during_read')
def bind_result(store,body,result,expected=None):
    """Re-read authority, bind only currently equal cold rows in one snapshot."""
    with store._lock:
        db=store._db
        if db.in_transaction:raise IdentityDenied('identity_snapshot_busy')
        before=db.execute('PRAGMA data_version').fetchone()[0];local_before=db.total_changes;db.execute('BEGIN')
        try:
            snap=capture(store,body)
            prior=expected or result.get('readIdentity')
            if prior is not None and prior!=snap['identityBinding']:raise IdentityDenied('identity_changed_during_read')
            subjects=sorted(set(body.get('subjectIds') or []));proofs=bindings(store,snap,subjects) if store._perspective(body)=='self' else {}
            canonical_rows=True
            for item in result.get('items',[]):
                row=db.execute('SELECT content,kind,slot,subject_id FROM memories WHERE id=? AND account=? AND chat=?',(item['id'],snap['namespace'],snap['chat'])).fetchone()
                if not row or any(item.get(k)!=row[col] for k,col in [('content','content'),('kind','kind'),('slot','slot'),('subjectId','subject_id')]):proofs={};canonical_rows=False;break
            observation=None
            if canonical_rows and len(subjects)==1 and store._perspective(body)=='self' and result.get('generation')==snap['generation']:
                epoch=getattr(store,'_resident_epoch',None)
                if epoch is None:epoch=store._resident_epoch=secrets.token_hex(32)
                # Identity/scope consistency for a freshly returned cold view.
                # This does not prove profile completeness or authorize reuse.
                observation={'version':1,'purpose':'shadow_observation',
                    'physicalScopeBinding':physical_binding(snap['physical'],snap['chat'],subjects,'shadow_observation'),
                    'identityBinding':snap['identityBinding'],'storeEpoch':epoch,'generation':snap['generation'],
                    'revision':digest(['shadow_observation_v1',snap])}
            if capture(store,body,snap['namespace'])!=snap:raise IdentityDenied('identity_changed_during_read')
            db.commit();confirm(store,body,snap)
            if db.execute('PRAGMA data_version').fetchone()[0]!=before or db.total_changes!=local_before:raise IdentityDenied('identity_snapshot_changed')
            return {**result,'readIdentity':snap['identityBinding'],'residentBindings':proofs,'observationBinding':observation}
        except Exception:db.rollback();raise
