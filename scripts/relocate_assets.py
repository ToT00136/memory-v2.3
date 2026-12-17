"""Opt-in asset relocation; default dry-run, no state/config/test-data moves.

Only models and Python/vendor binaries are eligible, never the runtime parent.
The current task uses this tool ONLY with new synthetic directories.
"""
import argparse
import json
from pathlib import Path
from services.atomic_files import atomic_json

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ('models', 'runtime/python313', 'runtime/vendor313', 'runtime/vendor')


def checked(root, destination):
    root, destination = Path(root).absolute(), Path(destination).absolute()
    for path in (root, destination):
        for parent in (path, *path.parents):
            if parent.is_symlink() or (hasattr(parent,'is_junction') and parent.is_junction()):
                raise ValueError('asset paths must not traverse links')
    root, destination = root.resolve(), destination.resolve()
    if root != ROOT and not root.is_relative_to(ROOT/'runtime/test-data'):
        raise ValueError('source must be current checkout or a synthetic test root')
    if destination.is_relative_to(root) or root.is_relative_to(destination):
        raise ValueError('source and asset destination must be disjoint')
    if any(part.casefold() == 'state' for path in (root,destination) for part in path.parts):
        raise ValueError('state paths are never eligible')
    return root, destination


def relocate(root=ROOT, destination=Path('C:/MemoryRuntime'), *, apply=False, journal=None):
    root,destination=checked(root,destination)
    paths=[name for name in ASSETS if (root/name).is_dir()]
    for name in paths:
        checked_asset = destination/name
        for parent in (checked_asset, *checked_asset.parents):
            if parent.is_symlink() or (hasattr(parent,'is_junction') and parent.is_junction()):
                raise ValueError('linked destination is not eligible')
        if (root/name).is_symlink() or (hasattr(root/name,'is_junction') and (root/name).is_junction()):
            raise ValueError('linked assets are not relocated')
        if (destination/name).exists(): raise ValueError('asset destination already exists')
    result={'format':1,'root':str(root),'destination':str(destination),'paths':paths,'status':'dry-run'}
    pth=root/'runtime/python313/python313._pth'
    if pth.is_file():
        result['originalPth']=pth.read_text(encoding='utf-8')
    if not apply: return result
    if journal is None: raise ValueError('explicit journal required for apply')
    journal=Path(journal).resolve()
    if not journal.is_relative_to(root) or 'state' in journal.parts:
        raise ValueError('journal must be inside source root and outside state')
    result['status']='moving';atomic_json(journal,result)
    for name in paths:
        target=destination/name;target.parent.mkdir(parents=True,exist_ok=True)
        (root/name).rename(target)  # same-volume directory rename, never recursive delete
    result['status']='moved';atomic_json(journal,result)
    if root == ROOT:
        moved_pth=destination/'runtime/python313/python313._pth'
        if moved_pth.is_file():
            original=result.get('originalPth','')
            temporary=moved_pth.with_suffix('.tmp')
            temporary.write_text(original.rstrip()+'\n'+str(root)+'\n',encoding='utf-8')
            temporary.replace(moved_pth)
        atomic_json(root/'assets.local.json',{'format':1,'resourceDir':str(destination),
                    'python':str(destination/'runtime/python313/python.exe')})
    return result


def rollback(journal):
    journal=Path(journal).resolve()
    if not journal.is_relative_to(ROOT) or 'state' in journal.parts: raise ValueError('invalid asset journal')
    value=json.loads(journal.read_text(encoding='utf-8'))
    if value.get('format')!=1 or value.get('status') not in ('moving','moved'):
        raise ValueError('no active relocation')
    root,destination=checked(value['root'],value['destination'])
    if not journal.is_relative_to(root) or not set(value['paths']).issubset(ASSETS):
        raise ValueError('invalid relocation paths')
    for name in value['paths']:
        original,target=root/name,destination/name
        for path in (original, target):
            for parent in (path, *path.parents):
                if parent.is_symlink() or (hasattr(parent,'is_junction') and parent.is_junction()):
                    raise ValueError('rollback must not traverse links')
        if original.exists() == target.exists(): raise ValueError('ambiguous relocation, no overwrite')
    for name in reversed(value['paths']):
        original,target=root/name,destination/name
        if target.exists():
            original.parent.mkdir(parents=True,exist_ok=True);target.rename(original)
    if root == ROOT:
        if 'originalPth' in value:
            pth=root/'runtime/python313/python313._pth'
            temporary=pth.with_suffix('.tmp');temporary.write_text(value['originalPth'],encoding='utf-8');temporary.replace(pth)
        pointer=root/'assets.local.json'
        if pointer.is_file():
            current=json.loads(pointer.read_text(encoding='utf-8'))
            if current.get('resourceDir')==str(destination):
                pointer.unlink()
    value['status']='rolled-back';atomic_json(journal,value)
    return value


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination',type=Path,default=Path('C:/MemoryRuntime'))
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--journal',type=Path,default=ROOT/'runtime/asset-relocation.json')
    parser.add_argument('--rollback',action='store_true')
    args=parser.parse_args()
    if args.rollback and not args.apply: parser.error('rollback requires --apply')
    result=rollback(args.journal) if args.rollback else relocate(destination=args.destination,apply=args.apply,journal=args.journal)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
