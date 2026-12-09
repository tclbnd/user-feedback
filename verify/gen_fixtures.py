#!/usr/bin/env python3
# Generates verification fixtures + ground-truth expectations for jsc harness.
import base64, hashlib, json, os, shutil, pathlib

V = pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work/verify')
FIX = V / 'fixtures'
DIST = FIX / 'dist'
BIGD = FIX / 'big-dist'
BIGL = FIX / 'big-ledgers.json'

B64ALPHA = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'

def vlq_encode_value(n):
    u = ((-n) << 1) | 1 if n < 0 else (n << 1)
    out = ''
    while True:
        digit = u & 31
        u >>= 5
        if u:
            out += B64ALPHA[digit | 32]
        else:
            out += B64ALPHA[digit]
            break
    return out

def encode_mappings(lines):
    # lines: list of lists of absolute segments dict(gen=col0, src=idx, sl=line0, sc=col0)
    # corrupt line represented as the raw string '__CORRUPT__'
    state = {'src': 0, 'sl': 0, 'sc': 0}
    out_lines = []
    for line in lines:
        if isinstance(line, str):
            out_lines.append(line)
            continue
        gen_col = 0
        segs = []
        for seg in line:
            dg = seg['gen'] - gen_col
            gen_col = seg['gen']
            vals = [dg]
            if 'src' in seg:
                vals += [seg['src'] - state['src'], seg['sl'] - state['sl'], seg['sc'] - state['sc']]
                state['src'] = seg['src']; state['sl'] = seg['sl']; state['sc'] = seg['sc']
            segs.append(''.join(vlq_encode_value(x) for x in vals))
        out_lines.append(','.join(segs))
    return ';'.join(out_lines)

def write_file(root, rel, content, binary=False):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        p.write_bytes(content)
    else:
        p.write_text(content, encoding='utf-8')
    return p

def b64(data):
    return base64.b64encode(data).decode('ascii')

def sri(alg, data):
    return alg + '-' + b64(hashlib.new(alg, data).digest())

def line_col(text, idx):
    line = text.count('\n', 0, idx) + 1
    last = text.rfind('\n', 0, idx)
    return line, idx - last  # 1-based column (last=-1 -> idx+1)

KEY_A = 'ERP_KEY_AAAAAAAAAAAAAAAAAAAA'
KEY_B = 'ERP_KEY_BBBBBBBBBBBBBBBBBBBB'
KEY_C1 = 'ERP_KEY_C1CCCCCCCCCCCCCCCCCC'
KEY_C2 = 'ERP_KEY_C2DDDDDDDDDDDDDDDDDD'
KEY_C3 = 'ERP_KEY_C3EEEEEEEEEEEEEEEEEE'
KEY_D1 = 'ERP_KEY_D1FFFFFFFFFFFFFFFFFF'
KEY_D2 = 'ERP_KEY_D2GGGGGGGGGGGGGGGGGG'

def build_rich_dist():
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)
    expected_creds = []

    def cred_record(rel, text, key, map_fields):
        idx = text.index(key)
        ln, col1 = line_col(text, idx)
        rec = {
            'file': rel, 'line': ln, 'column': col1,
            'source': rel, 'source_line': ln, 'source_column': col1, 'confirmed': False,
        }
        if map_fields:
            rec.update(map_fields)
        expected_creds.append(rec)
        return rec

    # ---- app.mjs (valid sha256, no credentials) ----
    app_text = "export const financeUiVersion = '4.0.0';\nexport const boot = () => 'ok';\n"
    write_file(DIST, 'app.mjs', app_text)
    app_digest = sri('sha256', app_text.encode('utf-8'))

    # ---- Case 1: external map, sha384 valid ----
    a_text = "// generated chunk-a banner\nexport const configA = { key: \"" + KEY_A + "\", mode: \"prod\" };\n"
    a_text += '//# sourceMappingURL=chunk-a.mjs.map\n'
    write_file(DIST, 'shards/chunk-a.mjs', a_text)
    a_src_content = "// original gateway a\nconst FINANCE_KEY_A = \"" + KEY_A + "\";\nexport { FINANCE_KEY_A };\n"
    a_src_lines = a_src_content.split('\n')
    a_sc0 = a_src_lines[1].index(KEY_A)
    a_idx = a_text.index(KEY_A)
    a_ln, a_col1 = line_col(a_text, a_idx)
    a_gen0 = a_col1 - 1
    a_map = {
        'version': 3,
        'sources': ['../src/finance/gateway-a.js'],
        'sourcesContent': [a_src_content],
        'names': [],
        'mappings': encode_mappings([[], [{'gen': a_gen0, 'src': 0, 'sl': 1, 'sc': a_sc0}]]),
    }
    write_file(DIST, 'shards/chunk-a.mjs.map', json.dumps(a_map))
    a_digest = sri('sha384', a_text.encode('utf-8'))
    cred_record('shards/chunk-a.mjs', a_text, KEY_A, {
        'source': '../src/finance/gateway-a.js', 'source_line': 2, 'source_column': a_sc0 + 1, 'confirmed': True})

    # ---- Case 2: inline charset base64 map, weak sha1 digest ----
    b_map = {
        'version': 3,
        'sources': ['gateway-b.ts'],
        'sourcesContent': ['// gateway b original\nexport const KEY_B = "' + KEY_B + '";\n'],
        'names': [],
        'mappings': '',
    }
    b_src_lines = b_map['sourcesContent'][0].split('\n')
    b_sc0 = b_src_lines[1].index(KEY_B)
    b_text_no_url = "// chunk-b inline map case\nconst keyB = '" + KEY_B + "';\n"
    b_idx = b_text_no_url.index(KEY_B)
    b_ln, b_col1 = line_col(b_text_no_url, b_idx)
    b_gen0 = b_col1 - 1
    b_map['mappings'] = encode_mappings([[], [{'gen': b_gen0, 'src': 0, 'sl': 1, 'sc': b_sc0}]])
    b_data = 'data:application/json;charset=utf-8;base64,' + b64(json.dumps(b_map).encode('utf-8'))
    b_text = b_text_no_url + '//# sourceMappingURL=' + b_data + '\n'
    write_file(DIST, 'shards/chunk-b.mjs', b_text)
    b_digest = 'sha1-' + b64(hashlib.sha1(b_text.encode('utf-8')).digest())
    cred_record('shards/chunk-b.mjs', b_text_no_url, KEY_B, {
        'source': 'gateway-b.ts', 'source_line': 2, 'source_column': b_sc0 + 1, 'confirmed': True})

    # ---- Case 3: negative VLQ deltas + one corrupt mapping line ----
    c_src_content = (
        'aaaaaaaaaa' + KEY_C1 + '\n'
        'middle filler source line\n'
        'bbb' + KEY_C3 + '\n'
    )
    c_src_lines = c_src_content.split('\n')
    c1_sc0 = c_src_lines[0].index(KEY_C1)   # 10
    c3_sc0 = c_src_lines[2].index(KEY_C3)   # 3 (negative col delta)
    c_text = (
        '// chunk-c line one ' + KEY_C1 + '\n'
        '// chunk-c line two ' + KEY_C2 + '\n'
        '// chunk-c line three ' + KEY_C3 + '\n'
        '// chunk-c trailing line\n'
    )
    c_text += '//# sourceMappingURL=chunk-c.mjs.map\n'
    write_file(DIST, 'shards/chunk-c.mjs', c_text)
    c1_idx = c_text.index(KEY_C1); c1_ln, c1_col1 = line_col(c_text, c1_idx)
    c2_idx = c_text.index(KEY_C2); c2_ln, c2_col1 = line_col(c_text, c2_idx)
    c3_idx = c_text.index(KEY_C3); c3_ln, c3_col1 = line_col(c_text, c3_idx)
    c_map = {
        'version': 3,
        'sources': ['c-original.js'],
        'sourcesContent': [c_src_content],
        'names': [],
        'mappings': encode_mappings([
            [{'gen': c1_col1 - 1, 'src': 0, 'sl': 0, 'sc': c1_sc0}],
            '!!!!',
            [{'gen': c3_col1 - 1, 'src': 0, 'sl': 2, 'sc': c3_sc0}],
            [],
        ]),
    }
    write_file(DIST, 'shards/chunk-c.mjs.map', json.dumps(c_map))
    c_digest = 'sha256-MALFORMED!!!not-base64'
    cred_record('shards/chunk-c.mjs', c_text, KEY_C1, {
        'source': 'c-original.js', 'source_line': 1, 'source_column': c1_sc0 + 1, 'confirmed': True})
    cred_record('shards/chunk-c.mjs', c_text, KEY_C2, None)  # corrupt line -> fallback
    cred_record('shards/chunk-c.mjs', c_text, KEY_C3, {
        'source': 'c-original.js', 'source_line': 3, 'source_column': c3_sc0 + 1, 'confirmed': True})

    # ---- Case 4: indexed sections map ----
    d_text = (
        '// chunk-d section one ' + KEY_D1 + '\n'
        'middle filler line for d\n'
        '// chunk-d section two ' + KEY_D2 + '\n'
    )
    d_text += '//# sourceMappingURL=chunk-d.mjs.map\n'
    write_file(DIST, 'shards/chunk-d.mjs', d_text)
    d1_idx = d_text.index(KEY_D1); d1_ln, d1_col1 = line_col(d_text, d1_idx)
    d2_idx = d_text.index(KEY_D2); d2_ln, d2_col1 = line_col(d_text, d2_idx)
    d1_src = 'dd1prefix' + KEY_D1
    d2_src = 'dd2' + KEY_D2
    d1_sc0 = d1_src.index(KEY_D1)
    d2_sc0 = d2_src.index(KEY_D2)
    d_map = {
        'version': 3,
        'sections': [
            {'offset': {'line': 0, 'column': 0}, 'map': {
                'version': 3, 'sources': ['d-part1.js'], 'sourcesContent': [d1_src], 'names': [],
                'mappings': encode_mappings([[{'gen': d1_col1 - 1, 'src': 0, 'sl': 0, 'sc': d1_sc0}]])}},
            {'offset': {'line': 2, 'column': 0}, 'map': {
                'version': 3, 'sources': ['d-part2.js'], 'sourcesContent': [d2_src], 'names': [],
                'mappings': encode_mappings([[{'gen': d2_col1 - 1, 'src': 0, 'sl': 0, 'sc': d2_sc0}]])}},
        ],
    }
    write_file(DIST, 'shards/chunk-d.mjs.map', json.dumps(d_map))
    d_digest = sri('sha256', b'completely-different-bytes-for-mismatch')
    cred_record('shards/chunk-d.mjs', d_text, KEY_D1, {
        'source': 'd-part1.js', 'source_line': 1, 'source_column': d1_sc0 + 1, 'confirmed': True})
    cred_record('shards/chunk-d.mjs', d_text, KEY_D2, {
        'source': 'd-part2.js', 'source_line': 1, 'source_column': d2_sc0 + 1, 'confirmed': True})

    # ---- assets / orphans / noise ----
    write_file(DIST, 'assets/style.css', 'body { color: #111; }\n')
    write_file(DIST, 'assets/logo.png', b'\x89PNG\r\n\x1a\nFAKEPNGBYTES', binary=True)
    write_file(DIST, 'assets/extra-orphan.js', '// orphan script not in manifest\n')
    write_file(DIST, 'assets/notes.txt', 'orphan notes\n')
    write_file(DIST, 'assets/bundle.js.map', json.dumps({'version': 3, 'mappings': ''}))
    write_file(DIST, 'shards/deep/helper.mjs', '// deep recursive shard, orphan\n')
    write_file(DIST, 'shards/deep/helper.map', json.dumps({'version': 3}))
    write_file(DIST, 'readme.md', '# dist readme orphan\n')
    (V / 'outside-secret.mjs').write_text('// outside root via ../../\n', encoding='utf-8')
    (FIX / 'escape-asset.txt').write_text('outside via ../\n', encoding='utf-8')

    # ---- manifest ----
    manifest = {
        'chunks': {
            'app': {'entry': 'app.mjs', 'digest': app_digest, 'deps': [], 'assets': ['assets/style.css']},
            'ext': {'entry': 'shards/chunk-a.mjs', 'digest': a_digest, 'deps': [], 'assets': ['assets/style.css', 'assets/logo.png']},
            'inline': {'entry': 'shards/chunk-b.mjs', 'digest': b_digest, 'deps': [], 'assets': []},
            'neg': {'entry': 'shards/chunk-c.mjs', 'digest': c_digest, 'deps': [], 'assets': []},
            'sect': {'entry': 'shards/chunk-d.mjs', 'digest': d_digest, 'deps': [], 'assets': []},
            'missing': {'entry': 'nope/missing.mjs', 'digest': app_digest, 'deps': [], 'assets': []},
            'escape': {'entry': '../../outside-secret.mjs', 'digest': app_digest, 'deps': [], 'assets': []},
            'assets-bad': {'entry': 'app.mjs', 'deps': [], 'assets': ['assets/missing.css', '../escape-asset.txt']},
            'cyc1': {'entry': 'app.mjs', 'digest': app_digest, 'deps': ['cyc2'], 'assets': []},
            'cyc2': {'entry': 'app.mjs', 'digest': app_digest, 'deps': ['cyc3'], 'assets': []},
            'cyc3': {'entry': 'app.mjs', 'digest': app_digest, 'deps': ['cyc1'], 'assets': []},
            'd1': {'entry': 'app.mjs', 'digest': app_digest, 'deps': ['d2'], 'assets': []},
            'd2': {'entry': 'app.mjs', 'digest': app_digest, 'deps': ['d1'], 'assets': []},
            'selfloop': {'entry': 'app.mjs', 'digest': app_digest, 'deps': ['selfloop'], 'assets': []},
        }
    }
    write_file(DIST, MANIFEST_NAME, json.dumps(manifest, indent=2))

    expected_audit = {
        'ok': True,
        'orphan_assets': [
            'assets/extra-orphan.js', 'assets/notes.txt', 'readme.md', 'shards/deep/helper.mjs',
        ],
        'broken_refs': [
            {'chunk': 'missing', 'path': 'nope/missing.mjs'},
            {'chunk': 'escape', 'path': '../../outside-secret.mjs'},
            {'chunk': 'assets-bad', 'path': 'assets/missing.css'},
            {'chunk': 'assets-bad', 'path': '../escape-asset.txt'},
        ],
        'sri_issues': [
            {'chunk': 'inline', 'path': 'shards/chunk-b.mjs', 'reason': 'weak_algorithm'},
            {'chunk': 'neg', 'path': 'shards/chunk-c.mjs', 'reason': 'malformed'},
            {'chunk': 'sect', 'path': 'shards/chunk-d.mjs', 'reason': 'mismatch'},
            {'chunk': 'assets-bad', 'path': 'app.mjs', 'reason': 'missing'},
        ],
        'module_cycles': [['cyc1', 'cyc2', 'cyc3'], ['d1', 'd2'], ['selfloop']],
        'credential_locations': sorted(expected_creds, key=lambda r: (r['file'], r['line'], r['column'], r['source'], r['source_line'], r['source_column'])),
    }
    (V / 'expected_audit.json').write_text(json.dumps(expected_audit, indent=2, ensure_ascii=False), encoding='utf-8')
    return expected_audit

MANIFEST_NAME = 'finance-ui-manifest.json'

def build_big_dist():
    if BIGD.exists():
        shutil.rmtree(BIGD)
    BIGD.mkdir(parents=True)
    chunks = {}
    for i in range(40):
        cid = 'shard-%02d' % i
        rel = 'chunks/%s.mjs' % cid
        body = "// %s\nconst v = %d;\nexport default v;\n" % (cid, i)
        write_file(BIGD, rel, body)
        digest = sri('sha256', body.encode('utf-8'))
        deps = []
        if i == 0:
            deps = ['shard-01', 'shard-39']
        elif i == 1:
            deps = ['shard-00']
        elif i == 39:
            deps = ['shard-00']
        chunks[cid] = {'entry': rel, 'digest': digest, 'deps': deps, 'assets': []}
    # a few recursive assets / orphans / maps
    write_file(BIGD, 'chunks/deep/nested.mjs', 'export const nested = 1;\n')
    write_file(BIGD, 'assets/piece.css', 'a{color:red}\n')
    write_file(BIGD, 'maps/extra.mjs.map', json.dumps({'version': 3}))
    write_file(BIGD, 'orphan-root.txt', 'x\n')
    write_file(BIGD, MANIFEST_NAME, json.dumps({'chunks': chunks}))

def build_big_ledgers():
    ledgers = []
    entities = ['cn-hq', 'us-west', 'eu-central', 'sg-apac']
    for i in range(4000):
        ent = entities[i % len(entities)]
        lid = 'lg-%05d' % i
        # create normalized duplicate pairs within entity for some indices
        if i % 50 == 0:
            vno = 'VCH-%04d' % (i // 50)
        elif i % 50 == 1:
            vno = 'vch  %04d' % (i // 50)  # whitespace variant of previous group? i//50 same for i and i+? careful
        else:
            vno = 'VCH-%05d' % i
        ledger = {
            'ledgerId': lid,
            'entity': ent,
            'voucherNo': vno,
            'erpCallbackUrl': 'https://erp.example.com/cb/%d' % i if i % 7 else 'http://127.0.0.1/cb',
            'voucherViewUrl': '/vouchers/%s' % lid,
            'attachmentUrl': 'https://files.example.com/inv/%s.pdf' % lid,
            'signAlg': 'sm2-sm3' if i % 3 else 'sha1-weak',
            'allowedCurrencies': ['CNY', 'USD', 'BTC' if i % 11 == 0 else 'EUR'],
            'erpHeaders': {'X-Entity': ent, 'X-Trace': 't%d' % i},
            'memoHtml': '<p>Approved <b>%d</b></p><script>alert(1)</script>' % i,
            'footnoteHtml': '<p>Audited %d</p>' % i,
            'reportCss': 'color: #111827; font-size: 14px; behavior: url(x.htc);',
            'approvalsFrom': [],
        }
        if i % 100 == 0:
            ledger['approvalsFrom'] = ['lg-%05d' % ((i + 1) % 4000)]
        if i % 100 == 1:
            ledger['approvalsFrom'] = ['lg-%05d' % ((i - 1) % 4000)]
        ledgers.append(ledger)
    cfg = {'ledgers': ledgers}
    BIGL.write_text(json.dumps(cfg), encoding='utf-8')

def build_vfs():
    dirs = {}
    files = {}
    extra_roots = [
        pathlib.Path('/private/tmp/zq-single-pilot-7bluelyi/N145/work/examples/finance-dist'),
    ]
    for root in [DIST, BIGD] + extra_roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dp = str(pathlib.Path(dirpath).resolve())
            dirs[dp] = [{'n': n, 't': 'd'} for n in sorted(dirnames)] + [{'n': n, 't': 'f'} for n in sorted(filenames)]
            for fn in filenames:
                fp = str(pathlib.Path(dirpath) / fn)
                try:
                    files[fp] = (pathlib.Path(fp).read_text(encoding='utf-8'))
                except UnicodeDecodeError:
                    files[fp] = pathlib.Path(fp).read_bytes().decode('latin-1')
    (V / 'vfs.json').write_text(json.dumps({'dirs': dirs, 'files': files}), encoding='utf-8')
    print('vfs dirs', len(dirs), 'files', len(files))

if __name__ == '__main__':
    ea = build_rich_dist()
    build_big_dist()
    build_big_ledgers()
    build_vfs()
    print('rich creds', len(ea['credential_locations']), 'orphans', len(ea['orphan_assets']))
    print('generated fixtures under', FIX)
