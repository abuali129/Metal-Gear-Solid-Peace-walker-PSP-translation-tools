"""
make_minimal_olang.py â€” Generate empty-body "stub" olangs for unused languages.

The game loads only the olang that matches the console's language setting.
Stubs keep the full header/entity/reference structure but replace the text
body with \\x00\\x00 and zero every text_off â†’ every string reads as empty.
They compress extremely well (~10:1) so they barely use page budget.

Two organisations exist in SLOT.DAT:

  Type A â€” 6-page sequential stacks (72 stacks total):
    N+0=EN  N+1=FR  N+2=DE  N+3=IT  N+4=JP  N+5=ES
    Each page holds ALL olangs for one language.
    Stub the 4 non-EN non-JP pages (FR/DE/IT/ES) for each stack.
    JP (N+4) has unique entity structure â€” leave it alone.

  Type B â€” Single pages with 6 olangs (30 pages total):
    One page contains one olang per language.
    Stub specific language sub-files within the page.

Usage:
  # Type A â€” sequential stacks
  python make_minimal_olang.py --all-stacks
  python make_minimal_olang.py --stack 24          # stack whose EN page = 24
  python make_minimal_olang.py --stack 24,30,66    # multiple stacks

  # Type B â€” single pages with 6 olangs
  python make_minimal_olang.py --all-pages
  python make_minimal_olang.py --page 984
  python make_minimal_olang.py --page 982 --copy-from 984

  # Common options
  --lang FR,DE,IT,ES       Languages to stub (default depends on mode)
  --slot-dir DIR           Original slot dir  (default: slotoriginal/slot)
  --out-dir DIR            Output modded dir  (default: slotmodded/slot)
  --dry-run                Show what would change without writing
"""

import struct, argparse, shutil
from pathlib import Path
from typing import Dict, List, Optional, Set

LANG_ID_TO_NAME: Dict[int, str] = {
    0x0d0e: 'EN', 0x0d32: 'FR', 0x0d45: 'DE',
    0x0d94: 'IT', 0x0db0: 'JP', 0x0ed0: 'ES',
}
ALL_LANGS = set(LANG_ID_TO_NAME.values())
# Expected stack order: EN FR DE IT JP ES  (JP always at offset 4)
STACK_ORDER = ['EN', 'FR', 'DE', 'IT', 'JP', 'ES']


# â”€â”€ Olang helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def olang_lang(data: bytes) -> str:
    """Return the primary language tag of an olang blob, or '?' on error."""
    try:
        _, _, ref_off, body_off = struct.unpack_from('<iiii', data, 16)
        rc = (body_off - ref_off) // 12
        if rc <= 0:
            return '?'
        counts: Dict[int, int] = {}
        for i in range(rc):
            lid = struct.unpack_from('<i', data, ref_off + i * 12)[0]
            counts[lid] = counts.get(lid, 0) + 1
        return LANG_ID_TO_NAME.get(max(counts, key=counts.get), '?')
    except Exception:
        return '?'


def make_minimal(data: bytes) -> bytes:
    """Return a stub copy: same header/entities/refs, body = \\x00\\x00,
    all text_off zeroed (â†’ every entry reads as empty string)."""
    _, _, ref_off, body_off = struct.unpack_from('<iiii', data, 16)
    rc = (body_off - ref_off) // 12
    out = bytearray(data[:body_off])
    for i in range(rc):
        base = ref_off + i * 12
        lang_id, _, flag = struct.unpack_from('<iii', out, base)
        struct.pack_into('<iii', out, base, lang_id, 0, flag)
    out += b'\x00\x00'
    return bytes(out)


def page_primary_lang(page_dir: Path) -> str:
    """Return the dominant language tag for a page directory."""
    counts: Dict[int, int] = {}
    for f in page_dir.glob('*.olang'):
        data = f.read_bytes()
        try:
            _, _, ref_off, body_off = struct.unpack_from('<iiii', data, 16)
            rc = (body_off - ref_off) // 12
            for i in range(rc):
                lid = struct.unpack_from('<i', data, ref_off + i * 12)[0]
                counts[lid] = counts.get(lid, 0) + 1
        except Exception:
            pass
    if not counts:
        return '??'
    return LANG_ID_TO_NAME.get(max(counts, key=counts.get), '?')


# â”€â”€ Stack detection (Type A) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def find_stacks(slot_root: Path) -> List[List[int]]:
    """Find all 72 sequential 6-page stacks (EN FR DE IT JP ES order).
    Returns list of [en_pid, fr_pid, de_pid, it_pid, jp_pid, es_pid]."""
    page_lang: Dict[int, str] = {}
    for d in slot_root.iterdir():
        if not d.is_dir() or not d.name.isdigit():
            continue
        n = sum(1 for _ in d.glob('*.olang'))
        if n == 0:
            continue
        page_lang[int(d.name)] = page_primary_lang(d)

    pid_set = set(page_lang)
    stacks: List[List[int]] = []
    for pid in sorted(pid_set):
        group = list(range(pid, pid + 6))
        if not all(p in pid_set for p in group):
            continue
        if [page_lang[p] for p in group] == STACK_ORDER:
            stacks.append(group)
    return stacks


# â”€â”€ Type B page detection â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def scan_type_b_pages(slot_root: Path) -> Dict[int, Dict[str, Path]]:
    """Find all pages where one page holds exactly 6 olangs, one per language.
    Returns {page_id: {lang: Path}}."""
    result: Dict[int, Dict[str, Path]] = {}
    for d in slot_root.iterdir():
        if not d.is_dir() or not d.name.isdigit():
            continue
        olangs = list(d.glob('*.olang'))
        if len(olangs) != 6:
            continue
        lang_map: Dict[str, Path] = {}
        ok = True
        for f in olangs:
            lang = olang_lang(f.read_bytes())
            if lang in lang_map:
                ok = False
                break
            lang_map[lang] = f
        if ok and set(lang_map.keys()) == ALL_LANGS:
            result[int(d.name)] = lang_map
    return result


# â”€â”€ Output helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def write_stub(src: Path, out: Path, dry_run: bool) -> tuple:
    """Write a stub of src to out. Returns (old_size, new_size)."""
    data = src.read_bytes()
    mini = make_minimal(data)
    if not dry_run:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(mini)
    return len(data), len(mini)


def copy_file(src: Path, out: Path, dry_run: bool) -> bool:
    """Copy src to out. Returns True if src existed."""
    if not src.exists():
        return False
    if not dry_run:
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out)
    return True


DRY = lambda dry_run: " [dry-run]" if dry_run else " written"


# â”€â”€ Processing: Type A stack page â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def process_stack_page(page_id: int, lang_tag: str,
                       slot_root: Path, out_root: Path,
                       langs_to_stub: Set[str], dry_run: bool) -> int:
    """Stub every olang in a Type-A non-EN non-JP page. Returns count written."""
    if lang_tag not in langs_to_stub:
        return 0
    src_dir = slot_root / str(page_id)
    out_dir = out_root  / str(page_id)
    written = 0
    for f in sorted(src_dir.glob('*.olang')):
        old_sz, new_sz = write_stub(f, out_dir / f.name, dry_run)
        print(f"    {f.name}  {old_sz:,}b â†’ stub {new_sz:,}b" + DRY(dry_run))
        written += 1
    return written


# â”€â”€ Processing: Type B single page â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def process_type_b_page(page_id: int, lang_map: Dict[str, Path],
                         langs_to_stub: Set[str], out_root: Path,
                         copy_en_from: Optional[Path], dry_run: bool):
    out_dir = out_root / str(page_id)
    any_action = False

    for lang, src_path in sorted(lang_map.items()):
        if lang not in langs_to_stub:
            continue
        old_sz, new_sz = write_stub(src_path, out_dir / src_path.name, dry_run)
        print(f"    {lang} {src_path.name}  {old_sz:,}b â†’ stub {new_sz:,}b" + DRY(dry_run))
        any_action = True

    if copy_en_from is not None:
        en_path = lang_map.get('EN')
        if en_path:
            src_mod = copy_en_from / en_path.name
            ok = copy_file(src_mod, out_dir / en_path.name, dry_run)
            if ok:
                print(f"    EN {en_path.name}  copied from {copy_en_from.name}/" + DRY(dry_run))
                any_action = True
            else:
                print(f"    EN {en_path.name}  copy-from source not found: {src_mod}")

    if not any_action:
        print(f"    (nothing to do for page {page_id})")


# â”€â”€ Main â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def main():
    ap = argparse.ArgumentParser(
        description='Generate empty-body stub olangs for unused languages',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    scope = ap.add_argument_group('Scope (one required)')
    scope.add_argument('--all-stacks', action='store_true',
                       help='Type A: stub FR/DE/IT/ES pages for all 72 sequential stacks')
    scope.add_argument('--stack', metavar='N[,N,â€¦]', default=None,
                       help='Type A: stub FR/DE/IT/ES pages for stack(s) whose EN page = N')
    scope.add_argument('--all-pages', action='store_true',
                       help='Type B: stub language sub-files inside all 30 six-lang pages')
    scope.add_argument('--page', metavar='N[,N,â€¦]', default=None,
                       help='Type B: stub language sub-files inside specific 6-lang page(s)')

    opts = ap.add_argument_group('Options')
    opts.add_argument('--lang', default=None,
                      help='Languages to stub, comma-separated (default: FR,DE,IT,ES)')
    opts.add_argument('--slot-dir', default='slotoriginal/slot',
                      help='Original extracted slot directory (default: slotoriginal/slot)')
    opts.add_argument('--out-dir', default='slotmodded/slot',
                      help='Output modded slot directory (default: slotmodded/slot)')
    opts.add_argument('--copy-from', type=int, default=None,
                      help='Type B: copy modded EN olang from this page\'s out-dir')
    opts.add_argument('--dry-run', action='store_true',
                      help='Show what would change without writing')

    args = ap.parse_args()

    # â”€â”€ Validate scope â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    mode_a = args.all_stacks or args.stack is not None
    mode_b = args.all_pages  or args.page  is not None
    if not mode_a and not mode_b:
        ap.error('Specify a scope: --all-stacks, --stack N, --all-pages, or --page N')
    if mode_a and mode_b:
        ap.error('--stack/--all-stacks and --page/--all-pages are mutually exclusive')

    slot_root = Path(args.slot_dir)
    out_root  = Path(args.out_dir)
    dry_run   = args.dry_run

    # Default stub languages differ by mode
    default_langs = 'FR,DE,IT,ES'   # JP excluded by default in both modes (JP is unique)
    langs_to_stub = set(l.strip().upper() for l in (args.lang or default_langs).split(','))

    print(f"Slot dir : {slot_root}")
    print(f"Out dir  : {out_root}")
    print(f"Stubbing : {', '.join(sorted(langs_to_stub))}")
    print(f"Dry run  : {dry_run}")
    print()

    # â”€â”€ Type A: sequential stacks â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    if mode_a:
        all_stacks = find_stacks(slot_root)
        stack_by_en = {s[0]: s for s in all_stacks}

        if args.all_stacks:
            target_stacks = all_stacks
        else:
            target_en_ids = [int(x.strip()) for x in args.stack.split(',')]
            target_stacks = []
            for en_pid in target_en_ids:
                if en_pid in stack_by_en:
                    target_stacks.append(stack_by_en[en_pid])
                else:
                    # Maybe they gave a non-EN page â€” find the stack containing it
                    found = next((s for s in all_stacks if en_pid in s), None)
                    if found:
                        target_stacks.append(found)
                        print(f"Note: page {en_pid} is at position "
                              f"{found.index(en_pid)} in stack starting at EN={found[0]}")
                    else:
                        print(f"WARNING: page {en_pid} is not part of any 6-page stack â€” skipped")

        print(f"Type A stacks to process: {len(target_stacks)}")
        total_written = 0

        for stack in target_stacks:
            en_pid = stack[0]
            lang_tags = STACK_ORDER  # EN FR DE IT JP ES
            jp_pid = stack[4]
            print(f"\n  Stack EN={en_pid} | "
                  + "  ".join(f"{lang}={pid}" for lang, pid in zip(lang_tags, stack)))
            print(f"    EN page {en_pid}: kept (translate this)")
            jp_in_langs = 'JP' in langs_to_stub
            if jp_in_langs:
                print(f"    JP page {jp_pid}: will be stubbed (--lang JP specified)")
            else:
                print(f"    JP page {jp_pid}: kept (add JP to --lang to stub)")

            for lang, pid in zip(lang_tags, stack):
                if lang == 'EN':
                    continue
                if lang == 'JP' and not jp_in_langs:
                    continue
                if lang not in langs_to_stub:
                    print(f"    {lang} page {pid}: skipped (not in --lang)")
                    continue
                src_dir = slot_root / str(pid)
                if not src_dir.is_dir():
                    print(f"    {lang} page {pid}: source dir not found â€” skipped")
                    continue
                n = sum(1 for _ in src_dir.glob('*.olang'))
                print(f"    {lang} page {pid}: stubbing {n} olang(s)")
                written = process_stack_page(pid, lang, slot_root, out_root,
                                             langs_to_stub, dry_run)
                total_written += written

        print(f"\nTotal stubs written: {total_written}" + (" (dry run)" if dry_run else ""))

    # â”€â”€ Type B: single pages with 6 olangs â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    else:
        all_b_pages = scan_type_b_pages(slot_root)

        if args.all_pages:
            target_ids = sorted(all_b_pages.keys())
        else:
            target_ids = [int(x.strip()) for x in args.page.split(',')]

        copy_en_from: Optional[Path] = None
        if args.copy_from is not None:
            if args.copy_from not in all_b_pages:
                print(f"WARNING: --copy-from page {args.copy_from} is not a 6-lang page")
            else:
                copy_en_from = out_root / str(args.copy_from)

        print(f"Type B pages to process: {len(target_ids)}")
        for pid in target_ids:
            if pid not in all_b_pages:
                print(f"  Page {pid}: not a 6-language page â€” skipped")
                continue
            print(f"\n  Page {pid}:")
            process_type_b_page(pid, all_b_pages[pid], langs_to_stub,
                                 out_root, copy_en_from, dry_run)

        print()
        print("Done." + (" (dry run)" if dry_run else ""))


if __name__ == '__main__':
    main()

