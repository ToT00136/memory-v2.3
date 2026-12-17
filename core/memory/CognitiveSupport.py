"""Current canonical dependencies for optional cognitive metadata, never new facts."""
import hashlib,json,sqlite3

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(value):return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()

def normalize_perspective(value):
    if not isinstance(value,str):raise ValueError('perspective must be a supported string')
    normalized=value.strip().casefold()
    if normalized in ('assistant','ai'):
        raise ValueError('assistant/ai perspective aliases are not supported; self is the default user-profile namespace')
    aliases={'self':'self','user':'user','third-person':'third-person','third_person':'third-person','third person':'third-person','observer':'third-person','hypothetical':'hypothetical'}
    result=aliases.get(normalized)
    if result is None:raise ValueError('unsupported perspective')
    return result

def canonical_domain(store,account,chat,subject,view,*,exclude=None,limit=128):
    columns={r[1] for r in store._db.execute('PRAGMA table_info(memories)')}
    if 'perspective' not in columns and view!='self':return [],0
    args=[account,chat,subject];where='account=? AND chat=? AND subject_id=? AND active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id)'
    for field in ('perspective_removed_at','perspective_removed_generation'):
        if field in columns:where+=' AND '+field+' IS NULL'
    if 'perspective' in columns:where+=' AND perspective=?';args.append(view)
    count=store._db.execute('SELECT count(*) FROM memories WHERE '+where,args).fetchone()[0]
    if exclude is not None:where+=' AND id<>?';args.append(exclude)
    ids=[r[0] for r in store._db.execute('SELECT id FROM memories WHERE '+where+' ORDER BY updated_at DESC,id LIMIT ?',(*args,limit))]
    return ids,count

def recall_sources(store, account, chat, memory_id, subject, perspective):
    return recall_sources_batch(store, account, chat, [{'id': memory_id, 'subject_id': subject}], perspective)[memory_id]


def recall_sources_batch(store, account, chat, memories, perspective):
    """One provenance query per bounded ID batch; no per-row schema probes."""
    from core.memory.IdentityConstitution import physical_account
    from core.memory.SourceTracing import normalize_source_id, ROLES, MAX_ORIGINAL
    if not memories:
        return {}
    has_perspective = 'perspective' in {r[1] for r in store._db.execute('PRAGMA table_info(memories)')}
    if not has_perspective and perspective != 'self':
        return {row['id']: [] for row in memories}
    physical = physical_account(store, account, chat)
    has_view = store._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='perspective_source_tombstones'").fetchone()
    rows = []
    for start in range(0, len(memories), 256):
        batch = memories[start:start + 256]
        marks = ','.join('?' for _ in batch)
        def revoked(table, view=False):
            return ('EXISTS(SELECT 1 FROM ' + table + ' t WHERE t.account IN (?,?) AND t.chat=s.chat '
                    'AND t.subject_id=s.subject_id ' + ('AND t.perspective=? ' if view else '') +
                    'AND (t.source_id=s.source_id OR (length(s.source_id)=64 AND '
                    "s.source_id NOT GLOB '*[^0-9a-fA-F]*' AND lower(t.source_id)=lower(s.source_id))))")
        gate = revoked('source_record_tombstones')
        args = [account, physical]
        if has_view:
            gate += ' OR ' + revoked('perspective_source_tombstones', True)
            args.extend([account, physical, perspective])
        args.extend([account, chat])
        if has_perspective:
            args.append(perspective)
        args.extend(r['id'] for r in batch)
        rows.extend(store._db.execute('SELECT s.memory_id AS linked_memory_id,s.subject_id AS linked_subject_id,s.source_id AS linked_source_id,sr.*,('
            + gate + ') AS revoked FROM sources s LEFT JOIN source_records sr ON sr.account=s.account '
            'AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id '
            'JOIN memories m ON m.id=s.memory_id AND m.account=s.account AND m.chat=s.chat AND m.subject_id=s.subject_id '
            'WHERE s.account=? AND s.chat=? ' + ('AND m.perspective=? ' if has_perspective else '') +
            'AND s.memory_id IN (' + marks + ') ORDER BY s.memory_id,s.source_id', args).fetchall())
    grouped = {row["id"]: [] for row in memories}
    subjects = {row['id']: row['subject_id'] for row in memories}
    for row in rows:
        if row["revoked"] or row['linked_subject_id'] != subjects[row['linked_memory_id']]:
            continue
        mid = row["linked_memory_id"]
        refs = grouped[mid]
        try:source=normalize_source_id(row['linked_source_id'],allow_legacy=True)
        except ValueError:continue
        record=None
        if row['source_id'] is not None:
            record={key:row[key] for key in row.keys() if key not in ('linked_source_id','linked_memory_id','linked_subject_id','revoked')}
            text=record['text'];start=record['source_start'];length=record['source_length']
            original=record['original_text']
            if (not isinstance(text,str) or not text.strip() or len(text)>getattr(store,'source_record_max',1200)
                    or type(record['observed_at']) is not int or record['observed_at']<=0
                    or type(start) is not int or start<0
                    or length is not None and (type(length) is not int or length<start+len(text))
                    or record['truncated'] not in (0,1) or record['time_unknown'] not in (0,1)
                    or record['role'] is not None and record['role'] not in ROLES
                    or original is not None and (not isinstance(original,str) or not 1<=len(original)<=MAX_ORIGINAL)):
                continue
            # Existing correction paths can replace an excerpt while retaining
            # its original. Content agreement is not a structural validity rule.
        refs.append({'source_id':source,'record':record})
    return grouped


def snapshot(store,account,chat,memory_id,perspective=None,subject=None):
    columns={r[1] for r in store._db.execute('PRAGMA table_info(memories)')}
    clauses=['id=?','account=?','chat=?','active=1','NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)']
    for field in ('perspective_removed_at','perspective_removed_generation'):
        if field in columns:clauses.append(field+' IS NULL')
    row=store._db.execute('SELECT * FROM memories m WHERE '+' AND '.join(clauses),(memory_id,account,chat)).fetchone()
    view=row['perspective'] if row is not None and 'perspective' in columns else 'self'
    if row is None or perspective is not None and view!=perspective or subject is not None and row['subject_id']!=subject:return None
    # A link or absent last source is not evidence. Include excerpt fingerprints,
    # so same-generation corrections/revocations cannot reuse an old derivative.
    from core.memory.IdentityConstitution import physical_account
    physical=physical_account(store,account,chat)
    refs_sql=('SELECT s.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start '
        'FROM sources s JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat '
        'AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id '
        'WHERE s.memory_id=? AND s.account=? AND s.chat=? AND s.subject_id=? '
        'AND NOT EXISTS(SELECT 1 FROM source_record_tombstones t WHERE t.account IN (s.account,?) '
        'AND t.chat=s.chat AND t.subject_id=s.subject_id AND lower(t.source_id)=lower(s.source_id))')
    refs_args=[memory_id,account,chat,row['subject_id'],physical]
    if store._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='perspective_source_tombstones'").fetchone():
        refs_sql+=(' AND NOT EXISTS(SELECT 1 FROM perspective_source_tombstones t WHERE t.account IN (s.account,?) '
            'AND t.chat=s.chat AND t.perspective=? AND t.subject_id=s.subject_id AND lower(t.source_id)=lower(s.source_id))')
        refs_args.extend([physical,view])
    refs=store._db.execute(refs_sql+' ORDER BY s.source_id',refs_args).fetchall()
    time=store._db.execute('SELECT * FROM memory_time WHERE memory_id=?',(memory_id,)).fetchone()
    fields={k:row[k] for k in ('id','account','chat','subject_id','kind','content','slot','confidence','importance','observed_at','updated_at','active','supersedes')}
    fields['perspective']=view
    fields['canonicalSchema']='explicit-view-v1' if 'perspective' in columns else 'legacy-self-only-v1'
    fields['time']=dict(time) if time else None
    claim=store._db.execute('SELECT claim_state,conflict_ids FROM memory_claims WHERE memory_id=?',(memory_id,)).fetchone()
    fields['claim']=dict(claim) if claim else None
    fields['sourceIds']=[r[0] for r in refs]
    fields['evidenceBasis']=[digest(list(r)) for r in refs]
    fields['basis']=digest(fields)
    return fields

def eligible(store,account,chat,memory_id,perspective=None,subject=None):
    row=snapshot(store,account,chat,memory_id,perspective,subject)
    return row if row and row['sourceIds'] and (row['claim'] or {}).get('claim_state','current')=='current' else None

def _fallback_perspective_scope(db,table,account,chat,memory_ids):
    """Bound a damaged derivative's fallback using still-present canonical rows."""
    columns={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
    if not {'account','chat','perspective'}.issubset(columns):
        raise sqlite3.DatabaseError('cannot establish derived perspective scope')
    ids=list(dict.fromkeys(memory_ids));marks=','.join('?' for _ in ids)
    rows=db.execute('SELECT id,perspective FROM memories WHERE account=? AND chat=? AND id IN ('+marks+')',
                    (account,chat,*ids)).fetchall()
    if {r[0] for r in rows}!=set(ids):
        raise sqlite3.DatabaseError('cannot establish canonical perspective scope')
    views=sorted({r[1] for r in rows})
    return 'account=? AND chat=? AND perspective IN ('+','.join('?' for _ in views)+')',(account,chat,*views)

def invalidate(db,account,chat,memory_ids):
    ids=list(dict.fromkeys(memory_ids))
    if not ids:return False
    marks=','.join('?' for _ in ids)
    # No DDL or commits: this hook composes with canonical correction/deletion.
    # Each optional family gets its own savepoint. A broken auxiliary index must
    # not roll back erasure in another family (especially corrected reflection
    # guidance, which may itself contain source-derived wording).
    degraded=False
    operations=[
        ('memory_gestalts',
         'DELETE FROM memory_gestalts WHERE account=? AND chat=? AND (seed_memory_id IN ('+marks+') OR id IN (SELECT gestalt_id FROM memory_gestalt_sources WHERE memory_id IN ('+marks+')))',
         (account,chat,*ids,*ids)),
        ('memory_inertia',
         'DELETE FROM memory_inertia WHERE account=? AND chat=? AND memory_id IN ('+marks+')',
         (account,chat,*ids)),
    ]
    for table,sql,args in operations:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():continue
        db.execute('SAVEPOINT cognitive_family_invalidate')
        try:
            db.execute(sql,args)
            db.execute('RELEASE cognitive_family_invalidate')
        except sqlite3.DatabaseError:
            db.execute('ROLLBACK TO cognitive_family_invalidate');db.execute('RELEASE cognitive_family_invalidate')
            degraded=True
            # Keep a perspective-local mutation local even when dependency
            # columns are unusable. Canonical donors still exist at this point.
            db.execute('SAVEPOINT cognitive_family_fallback')
            try:
                where,args=_fallback_perspective_scope(db,table,account,chat,ids)
                db.execute('DELETE FROM '+table+' WHERE '+where,args)
                db.execute('RELEASE cognitive_family_fallback')
            except sqlite3.DatabaseError:
                db.execute('ROLLBACK TO cognitive_family_fallback');db.execute('RELEASE cognitive_family_fallback')
                # Do not acknowledge revocation while an unerased optional
                # table may still contain source-derived content.
                raise
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_reflections'").fetchone():
        from core.memory.ReflectionMemory import invalidate as invalidate_reflections
        degraded=invalidate_reflections(db,account,chat,ids) or degraded
    return degraded
