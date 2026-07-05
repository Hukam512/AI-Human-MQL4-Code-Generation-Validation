#!/usr/bin/env python3
"""
wz_protocol.py  —  WZLanguage Validator, ZSNAP Generator, Registry Builder
Version: 2.1
Protocol: WZLanguage v2.1 / WORLDSZIPSNAPSHOT

Commands:
  scan      <dir>   Find all files with / without WZ_START blocks
  validate  <file>  Validate one file against all 16 WZCHK checks
  zsnap     <file>  Print the ZSNAP header for a file
  registry  <dir>   Build wz_registry.json from all WZLanguage files
  inject    <file>  Add a skeleton WZ_START block to a file

Examples:
  python wz_protocol.py scan .
  python wz_protocol.py validate T1_DualEMA.mq4
  python wz_protocol.py zsnap   T1_DualEMA.mq4
  python wz_protocol.py registry .
  python wz_protocol.py inject  NewIndicator.mq4
"""

import os, re, sys, json, hashlib
from datetime import date
from typing import Dict, List, Optional, Tuple, Any

VERSION = "2.1"
SUPPORTED_EXTS = {'.mq4', '.mq5', '.mql5', '.mqh', '.py'}
SKIP_DIRS = {'__pycache__', '.git', 'node_modules', '.idea', 'venv', 'env'}
VALID_TYPES = {'EA', 'Indicator', 'Script', 'Library', 'Include'}
ALL_CHECKS = [
    'WZ_EXISTS', 'WZ_TEMPLATE', 'WZ_NAME', 'WZ_TYPE', 'WZ_VERSION',
    'WZ_DEPENDS', 'WZ_USES', 'WZ_STRATEGY', 'WZ_INPUTS', 'WZ_SUMMARY',
    'WZ_AUTHOR', 'WZ_DATE', 'WZ_TAGS', 'WZ_FUNCS', 'WZ_GLOBALS',
    'WZ_INTEGRITY',
]


def strip_comments(code: str) -> str:
    result, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        if c in ('"', "'"):
            q = c; result.append(c); i += 1
            while i < n:
                sc = code[i]
                if sc == '\\' and i + 1 < n:
                    result.append(sc); i += 1; result.append(code[i])
                elif sc == q:
                    result.append(sc); i += 1; break
                else:
                    result.append(sc)
                i += 1
            continue
        if c == '/' and i + 1 < n and code[i+1] == '/':
            i += 2
            while i < n and code[i] != '\n': i += 1
            if i < n: result.append('\n'); i += 1
            continue
        if c == '/' and i + 1 < n and code[i+1] == '*':
            i += 2
            while i < n:
                if code[i] == '*' and i+1 < n and code[i+1] == '/':
                    i += 2; break
                if code[i] == '\n': result.append('\n')
                i += 1
            continue
        result.append(c); i += 1
    return ''.join(result)


def _md5_12(text: str) -> str:
    return hashlib.md5(text.encode('utf-8', errors='replace')).hexdigest()[:12]


def integrity_hash(code: str) -> str:
    impl = re.sub(r'/\*\s*WZ_START.*?WZ_END\s*\*/', '', code, flags=re.DOTALL)
    impl = re.sub(r'^(?:ZSNAP|DESC|FUNC|DEFN|WZ|WZCHK|PATH)\|[^\n]*\n?', '', impl, flags=re.M)
    impl = strip_comments(impl)
    impl = re.sub(r'\s+', '', impl)
    return _md5_12(impl)


def extract_wz_blocks(code: str) -> List[str]:
    blocks = []
    for m in re.finditer(r'/\*\s*WZ_START\s*\n(.*?)WZ_END\s*\*/', code, re.DOTALL):
        blocks.append(m.group(1))
    if blocks: return blocks
    in_block, current = False, []
    for line in code.split('\n'):
        s = line.strip()
        if 'WZ_START' in s and not in_block:
            in_block = True; continue
        if 'WZ_END' in s and in_block:
            blocks.append('\n'.join(current)); current = []; in_block = False; continue
        if in_block:
            current.append(re.sub(r'^//\s?', '', s))
    return blocks


def parse_wz_block(raw: str) -> Dict[str, Any]:
    result, cur_key, cur_sub, is_dict = {}, None, None, False
    for raw_line in raw.split('\n'):
        line = raw_line.rstrip()
        m = re.match(r'^([A-Z][A-Z0-9_]*):\s+(.+)$', line)
        if m:
            result[m.group(1)] = m.group(2).strip()
            cur_key = m.group(1); cur_sub = None; is_dict = False; continue
        m = re.match(r'^([A-Z][A-Z0-9_]*):\s*$', line)
        if m:
            cur_key = m.group(1); cur_sub = None
            result[cur_key] = []; is_dict = False; continue
        m = re.match(r'^( {2,})([A-Z][A-Z0-9_]*):\s*$', line)
        if m and cur_key:
            cur_sub = m.group(2)
            if not is_dict: result[cur_key] = {}; is_dict = True
            result[cur_key][cur_sub] = []; continue
        m = re.match(r'^ *- (.+)$', line)
        if m:
            val = m.group(1).strip()
            if cur_key is None: continue
            if is_dict and cur_sub:
                result[cur_key][cur_sub].append(val)
            elif not is_dict and isinstance(result.get(cur_key), list):
                result[cur_key].append(val)
            continue
        m = re.match(r'^ {2,}(.+)$', line)
        if m and cur_key and isinstance(result.get(cur_key), str):
            result[cur_key] += ' ' + m.group(1).strip()
    return result


def extract_functions(code: str) -> List[str]:
    clean = strip_comments(code)
    seen, funcs = set(), []
    pat = re.compile(
        r'(?:^[ \t]*)(?:void|int|double|string|bool|long|datetime|color|'
        r'uchar|ushort|uint|ulong|char|short|float)\s+(?:\w+::)?(\w+)\s*\(',
        re.M)
    for m in pat.finditer(clean):
        if m.group(1) not in seen: seen.add(m.group(1)); funcs.append(m.group(1))
    return funcs


def extract_globals(code: str) -> List[str]:
    clean = strip_comments(code)
    globs = []
    for m in re.finditer(
        r'^(?:double|int|string|bool|datetime|color|uint|ulong|long)\s+(g_\w+)\s*[;=]',
        clean, re.M):
        if clean[:m.start()].count('{') <= clean[:m.start()].count('}'):
            globs.append(m.group(1))
    return globs


def extract_defines(code: str) -> List[str]:
    return re.findall(r'#define\s+(\w+)', strip_comments(code))


def extract_inputs(code: str) -> List[Dict[str, str]]:
    clean = strip_comments(code)
    inputs = []
    for m in re.finditer(
        r'\b(input|extern|sinput)\s+(\w+)\s+(\w+)(?:\s*=\s*([^;/\n]+?))?\s*;', clean, re.M):
        d = m.group(4)
        inputs.append({'keyword': m.group(1), 'type': m.group(2),
                       'name': m.group(3), 'default': d.strip() if d else ''})
    return inputs


class CheckResult:
    PASS = 'PASS'; FAIL = 'FAIL'; WARN = 'WARN'; SKIP = 'SKIP'


def run_wzchk(code, parsed, filepath=None, registry=None):
    results = {}
    def rec(cid, status, detail=''):
        results[cid] = {'status': status, 'detail': detail}

    rec('WZ_EXISTS', CheckResult.PASS, 'WZ_START block found')

    tmpl = str(parsed.get('TEMPLATE', ''))
    if not tmpl: rec('WZ_TEMPLATE', CheckResult.FAIL, 'TEMPLATE missing')
    elif not re.match(r'^[A-Z][A-Z0-9]{1,7}$', tmpl): rec('WZ_TEMPLATE', CheckResult.FAIL, f'TEMPLATE "{tmpl}" invalid')
    else: rec('WZ_TEMPLATE', CheckResult.PASS, f'TEMPLATE={tmpl}')

    nm = str(parsed.get('NAME', ''))
    if not nm: rec('WZ_NAME', CheckResult.FAIL, 'NAME missing')
    elif len(nm) > 60: rec('WZ_NAME', CheckResult.FAIL, f'NAME too long ({len(nm)})')
    else: rec('WZ_NAME', CheckResult.PASS, f'NAME="{nm}"')

    ft = str(parsed.get('TYPE', ''))
    if ft in VALID_TYPES: rec('WZ_TYPE', CheckResult.PASS, f'TYPE={ft}')
    elif not ft: rec('WZ_TYPE', CheckResult.FAIL, 'TYPE missing')
    else: rec('WZ_TYPE', CheckResult.FAIL, f'TYPE="{ft}" invalid')

    ver = str(parsed.get('VERSION', ''))
    if re.match(r'^\d+\.\d+$', ver): rec('WZ_VERSION', CheckResult.PASS, f'VERSION={ver}')
    elif not ver: rec('WZ_VERSION', CheckResult.FAIL, 'VERSION missing')
    else: rec('WZ_VERSION', CheckResult.FAIL, f'VERSION="{ver}" not MAJOR.MINOR')

    dep = str(parsed.get('DEPENDS', '')).strip().lower()
    if dep in ('', '(none)', 'none'): rec('WZ_DEPENDS', CheckResult.PASS, 'DEPENDS=(none)')
    elif parsed.get('DEPENDS'): rec('WZ_DEPENDS', CheckResult.PASS, f'DEPENDS={parsed["DEPENDS"]}')
    else: rec('WZ_DEPENDS', CheckResult.FAIL, 'DEPENDS missing')

    uses = str(parsed.get('USES', '')).strip().lower()
    if uses in ('', '(none)', 'none'): rec('WZ_USES', CheckResult.PASS, 'USES=(none)')
    elif parsed.get('USES'): rec('WZ_USES', CheckResult.PASS, f'USES={parsed["USES"]}')
    else: rec('WZ_USES', CheckResult.FAIL, 'USES missing')

    strat = parsed.get('STRATEGY')
    if not strat: rec('WZ_STRATEGY', CheckResult.FAIL, 'STRATEGY missing')
    elif isinstance(strat, dict):
        missing = [s for s in ('ENTRY', 'EXIT') if s not in strat or not strat[s]]
        if missing: rec('WZ_STRATEGY', CheckResult.FAIL, f'Missing: {", ".join(missing)}')
        else: rec('WZ_STRATEGY', CheckResult.PASS, 'ENTRY and EXIT present')
    elif isinstance(strat, str) and len(strat) > 10: rec('WZ_STRATEGY', CheckResult.PASS, f'Length={len(strat)}')
    else: rec('WZ_STRATEGY', CheckResult.FAIL, 'STRATEGY too short or empty')

    inp = parsed.get('INPUTS')
    if inp is None: rec('WZ_INPUTS', CheckResult.FAIL, 'INPUTS missing')
    else: rec('WZ_INPUTS', CheckResult.PASS, f'INPUTS present')

    sm = str(parsed.get('SUMMARY', ''))
    if not sm: rec('WZ_SUMMARY', CheckResult.FAIL, 'SUMMARY missing')
    elif len(sm) < 10: rec('WZ_SUMMARY', CheckResult.FAIL, f'SUMMARY too short ({len(sm)})')
    else: rec('WZ_SUMMARY', CheckResult.PASS, f'Length={len(sm)}')

    au = str(parsed.get('AUTHOR', ''))
    if not au: rec('WZ_AUTHOR', CheckResult.FAIL, 'AUTHOR missing')
    else: rec('WZ_AUTHOR', CheckResult.PASS, f'AUTHOR="{au}"')

    dt = str(parsed.get('DATE', ''))
    if not dt: rec('WZ_DATE', CheckResult.FAIL, 'DATE missing')
    else:
        try: date.fromisoformat(dt); rec('WZ_DATE', CheckResult.PASS, f'DATE={dt}')
        except: rec('WZ_DATE', CheckResult.FAIL, f'DATE="{dt}" invalid')

    tg = str(parsed.get('TAGS', ''))
    if not tg: rec('WZ_TAGS', CheckResult.FAIL, 'TAGS missing')
    else:
        tags = [t.strip() for t in tg.split(',') if t.strip()]
        if len(tags) < 2: rec('WZ_TAGS', CheckResult.FAIL, f'Only {len(tags)} tag(s)')
        else: rec('WZ_TAGS', CheckResult.PASS, f'{len(tags)} tags')

    funcs_block = parsed.get('FUNCS')
    if funcs_block is None: rec('WZ_FUNCS', CheckResult.FAIL, 'FUNCS missing')
    else:
        code_funcs = set(extract_functions(code))
        if isinstance(funcs_block, str):
            block_names = {f.strip() for f in funcs_block.split(',') if f.strip()}
        elif isinstance(funcs_block, list):
            raw = ' '.join(funcs_block)
            block_names = {f.strip() for f in raw.split(',') if f.strip()}
        else: block_names = set()
        extra_block = block_names - code_funcs
        extra_code = code_funcs - block_names
        if extra_block or extra_code:
            details = []
            if extra_block: details.append(f'In FUNCS not in code: {", ".join(sorted(extra_block))}')
            if extra_code: details.append(f'In code not in FUNCS: {", ".join(sorted(extra_code))}')
            rec('WZ_FUNCS', CheckResult.FAIL, ' | '.join(details))
        else: rec('WZ_FUNCS', CheckResult.PASS, f'{len(block_names)} matched')

    globs_block = parsed.get('GLOBALS')
    if globs_block is None: rec('WZ_GLOBALS', CheckResult.FAIL, 'GLOBALS missing')
    else:
        code_globs = set(extract_globals(code))
        bs = globs_block if isinstance(globs_block, str) else ' '.join(globs_block) if isinstance(globs_block, list) else ''
        block_globs = {g.strip() for g in bs.split(',') if g.strip() and g.strip().lower() not in ('(none)', 'none')}
        if block_globs - code_globs or code_globs - block_globs:
            d = []
            if block_globs - code_globs: d.append(f'In GLOBALS not in code: {", ".join(sorted(block_globs - code_globs))}')
            if code_globs - block_globs: d.append(f'In code not in GLOBALS: {", ".join(sorted(code_globs - block_globs))}')
            rec('WZ_GLOBALS', CheckResult.FAIL, ' | '.join(d))
        else: rec('WZ_GLOBALS', CheckResult.PASS, f'{len(block_globs)} matched')

    integ = str(parsed.get('INTEGRITY', ''))
    if not integ or integ == '000000000000':
        rec('WZ_INTEGRITY', CheckResult.SKIP, 'INTEGRITY not computed')
    else:
        computed = integrity_hash(code)
        if computed == integ: rec('WZ_INTEGRITY', CheckResult.PASS, f'Matched: {computed}')
        else: rec('WZ_INTEGRITY', CheckResult.FAIL, f'Declared={integ} Computed={computed}')

    return results


def wzchk_summary(results):
    c = {'PASS': 0, 'FAIL': 0, 'WARN': 0, 'SKIP': 0}
    for r in results.values(): c[r['status']] = c.get(r['status'], 0) + 1
    return c['PASS'], c['FAIL'], c['WARN'], c['SKIP'], 'PASS' if c['FAIL'] == 0 else 'FAIL'


def generate_zsnap(filepath, code, parsed, results, idx=0, total=1):
    fname = os.path.basename(filepath)
    lc = code.count('\n') + 1
    bc = len(code.encode('utf-8'))
    sz = f"{bc}B" if bc < 1024 else f"{bc/1024:.1f}KB"
    funcs = extract_functions(code)
    defs = extract_defines(code)
    p, f, w, s, status = wzchk_summary(results)
    ver = str(parsed.get('VERSION', '?'))
    integ = integrity_hash(code)
    proof = len(re.findall(r'//\s*WZ_PROOF', code))
    try: rel = os.path.relpath(filepath).replace('\\', '/')
    except: rel = fname
    label = fname if total == 1 else f"{fname}[block{idx+1}]"
    return '\n'.join([
        f"ZSNAP|{label}|{lc}L|{sz}|{_md5_12(code)}",
        f"DESC|{str(parsed.get('SUMMARY',''))[:80]}",
        f"FUNC|{len(funcs)}|{','.join(funcs)}",
        f"DEFN|{len(defs)}|{','.join(defs)}",
        f"WZ|ver={ver}|integ={integ}|proof={proof}",
        f"WZCHK|PASS={p}|FAIL={f}|WARN={w}|SKIP={s}|{status}",
        f"PATH|{rel}",
    ])


def cmd_scan(directory):
    print(f"\n  WZProtocol v{VERSION} — Scan\n")
    found = missing = 0
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in sorted(files):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in SUPPORTED_EXTS: continue
            fp = os.path.join(root, fn)
            try: code = open(fp, 'r', encoding='utf-8', errors='replace').read()
            except: continue
            blocks = extract_wz_blocks(code)
            if blocks:
                for i, raw in enumerate(blocks):
                    p = parse_wz_block(raw)
                    print(f"    [FOUND] {fn}  T={p.get('TEMPLATE','?')} v={p.get('VERSION','?')} {p.get('NAME','')}")
                found += 1
            else:
                print(f"    [-----] {fn}"); missing += 1
    print(f"\n  {found} with WZLanguage, {missing} without\n")


def cmd_validate(filepath):
    print(f"\n  WZProtocol v{VERSION} — Validate\n  File: {filepath}\n")
    try: code = open(filepath, 'r', encoding='utf-8', errors='replace').read()
    except Exception as e: print(f"  ERROR: {e}\n"); return
    blocks = extract_wz_blocks(code)
    if not blocks: print(f"  FAIL: No WZ_START block found\n"); return
    for i, raw in enumerate(blocks):
        parsed = parse_wz_block(raw)
        results = run_wzchk(code, parsed, filepath)
        if len(blocks) > 1: print(f"  -- Block {i+1}/{len(blocks)}: TEMPLATE={parsed.get('TEMPLATE','?')} --")
        for cid in ALL_CHECKS:
            if cid not in results: continue
            r = results[cid]
            sym = {'PASS': '[OK]', 'FAIL': '[XX]', 'WARN': '[!!]', 'SKIP': '[~~]'}.get(r['status'], '[??]')
            print(f"    {sym} {cid:<18s} {r['status']:<4s} {r['detail']}")
        p, f, w, s, status = wzchk_summary(results)
        print(f"\n  WZCHK|PASS={p}|FAIL={f}|WARN={w}|SKIP={s}|{status}\n")


def cmd_zsnap(filepath):
    print(f"\n  WZProtocol v{VERSION} — ZSNAP\n")
    try: code = open(filepath, 'r', encoding='utf-8', errors='replace').read()
    except Exception as e: print(f"  ERROR: {e}\n"); return
    blocks = extract_wz_blocks(code)
    if not blocks:
        results = {'WZ_EXISTS': {'status': 'FAIL', 'detail': 'No block'}}
        print(generate_zsnap(filepath, code, {}, results) + '\n'); return
    for i, raw in enumerate(blocks):
        parsed = parse_wz_block(raw)
        results = run_wzchk(code, parsed, filepath)
        print(generate_zsnap(filepath, code, parsed, results, i, len(blocks)) + '\n')


def cmd_registry(directory):
    print(f"\n  WZProtocol v{VERSION} — Registry\n")
    reg = {}
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in sorted(files):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in SUPPORTED_EXTS: continue
            fp = os.path.join(root, fn)
            try: code = open(fp, 'r', encoding='utf-8', errors='replace').read()
            except: continue
            blocks = extract_wz_blocks(code)
            if not blocks: continue
            for i, raw in enumerate(blocks):
                parsed = parse_wz_block(raw)
                results = run_wzchk(code, parsed, fp)
                p, f, w, s, status = wzchk_summary(results)
                tid = parsed.get('TEMPLATE', f'{fn}_{i}')
                try: rel = os.path.relpath(fp).replace('\\', '/')
                except: rel = fn
                reg[tid] = {
                    'file': fn, 'path': rel,
                    'name': parsed.get('NAME', ''), 'type': parsed.get('TYPE', ''),
                    'version': parsed.get('VERSION', ''), 'depends': parsed.get('DEPENDS', ''),
                    'uses': parsed.get('USES', []), 'summary': parsed.get('SUMMARY', ''),
                    'author': parsed.get('AUTHOR', ''), 'date': parsed.get('DATE', ''),
                    'tags': parsed.get('TAGS', ''), 'functions': extract_functions(code),
                    'globals': extract_globals(code), 'defines': extract_defines(code),
                    'inputs': extract_inputs(code), 'integrity': integrity_hash(code),
                    'wzchk': {'status': status, 'pass': p, 'fail': f, 'warn': w, 'skip': s,
                              'checks': {k: v['status'] for k, v in results.items()}},
                }
    outpath = os.path.join(directory, 'wz_registry.json')
    with open(outpath, 'w', encoding='utf-8') as fh: json.dump(reg, fh, indent=2)
    print(f"  {len(reg)} template(s) -> {outpath}\n")
    for tid, info in sorted(reg.items()):
        sym = 'OK' if info['wzchk']['status'] == 'PASS' else 'XX'
        print(f"    [{sym}] {tid}: {info['name']}")
    print()


def cmd_inject(filepath):
    print(f"\n  WZProtocol v{VERSION} — Inject\n")
    try: code = open(filepath, 'r', encoding='utf-8', errors='replace').read()
    except Exception as e: print(f"  ERROR: {e}\n"); return
    if extract_wz_blocks(code): print(f"  Already has WZ_START block.\n"); return
    funcs = extract_functions(code); globs = extract_globals(code)
    inputs = extract_inputs(code); defs = extract_defines(code)
    fname = os.path.splitext(os.path.basename(filepath))[0]
    today = date.today().isoformat()
    fl = ', '.join(funcs) if funcs else '(none)'
    gl = ', '.join(globs) if globs else '(none)'
    ib = '\n'.join(f"  - {i['name']}: {i['type']} = {i['default']} // TODO" for i in inputs) or '  (none)'
    skeleton = f"""
/* WZ_START
PROTOCOL: WZLanguage v2.1
TEMPLATE: TODO
NAME: {fname}
TYPE: Indicator
VERSION: 1.0
STRATEGY: TODO
FUNCS: {fl}
GLOBALS: {gl}
AI_RULES:
  READ_THIS_BLOCK_FIRST: yes
  ON_CONFLICT_BLOCK_VS_CODE: report both, do not silently choose
  ON_MODIFY: update VERSION, DATE, INTEGRITY; update FUNCS and GLOBALS if functions or globals changed
  NEVER: remove WZ_ functions, add OrderSend without updating STRATEGY, delete this block
WZ_END */

"""
    prop_end = 0
    for m in re.finditer(r'^#property\s+', code, re.M):
        le = code.find('\n', m.start()); prop_end = max(prop_end, le + 1)
    new_code = (code[:prop_end] + skeleton + code[prop_end:]) if prop_end else skeleton + code
    out_path = filepath + '.wz_injected'
    with open(out_path, 'w', encoding='utf-8') as fh: fh.write(new_code)
    print(f"  Skeleton injected: {out_path}")
    print(f"  Functions: {fl}")
    print(f"  Globals: {gl}")
    print(f"  Inputs: {len(inputs)}")
    print(f"  Defines: {', '.join(defs) or '(none)'}\n")


USAGE = f"""
  WZProtocol v{VERSION} — WZLanguage Validator
  Commands: scan, validate, zsnap, registry, inject
  Example:  python wz_protocol.py validate T1_DualEMA.mq4
"""

def main():
    if len(sys.argv) < 2: print(USAGE); return
    cmd, path = sys.argv[1].lower(), sys.argv[2] if len(sys.argv) > 2 else '.'
    {'scan': lambda: cmd_scan(path), 'validate': lambda: cmd_validate(path),
     'zsnap': lambda: cmd_zsnap(path), 'registry': lambda: cmd_registry(path),
     'inject': lambda: cmd_inject(path)}.get(cmd, lambda: print(f"Unknown: {cmd}"))()

if __name__ == '__main__': main()
