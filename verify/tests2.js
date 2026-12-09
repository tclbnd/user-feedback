// ---- rich dist audit vs Python ground truth ----
var expectedAudit = JSON.parse(read(VFY + '/expected_audit.json'));
var auditRes = auditFinanceUi(DIST_DIR);
eq('audit full deep result', auditRes, expectedAudit);
eq('audit broken_refs', auditRes.broken_refs, expectedAudit.broken_refs);
eq('audit sri_issues', auditRes.sri_issues, expectedAudit.sri_issues);
eq('audit orphan_assets', auditRes.orphan_assets, expectedAudit.orphan_assets);
eq('audit module_cycles', auditRes.module_cycles, expectedAudit.module_cycles);
eq('audit credential_locations', auditRes.credential_locations, expectedAudit.credential_locations);

// explicit map-shape spot checks
var creds = auditRes.credential_locations;
check('cred count 7', creds.length === 7);
var extA = creds.find(function (c) { return c.file === 'shards/chunk-a.mjs'; });
check('external map confirmed', extA && extA.confirmed === true && extA.source === '../src/finance/gateway-a.js' && extA.source_line === 2 && extA.source_column === 24);
var inlB = creds.find(function (c) { return c.file === 'shards/chunk-b.mjs'; });
check('inline charset map confirmed', inlB && inlB.confirmed === true && inlB.source === 'gateway-b.ts' && inlB.source_column === 23);
var badLineC2 = creds.find(function (c) { return c.file === 'shards/chunk-c.mjs' && c.line === 2; });
check('corrupt line isolated fallback', badLineC2 && badLineC2.confirmed === false && badLineC2.source === 'shards/chunk-c.mjs' && badLineC2.source_line === 2);
var negC3 = creds.find(function (c) { return c.file === 'shards/chunk-c.mjs' && c.line === 3; });
check('negative VLQ line still maps', negC3 && negC3.confirmed === true && negC3.source_column === 4);
var secD2 = creds.find(function (c) { return c.file === 'shards/chunk-d.mjs' && c.line === 3; });
check('sections offset map', secD2 && secD2.confirmed === true && secD2.source === 'd-part2.js' && secD2.source_line === 1 && secD2.source_column === 4);

// ---- shipped example dist must stay clean (real manifest + real digest) ----
var shipped = auditFinanceUi(WORK_ROOT + '/examples/finance-dist');
eq('shipped broken refs', shipped.broken_refs, []);
eq('shipped sri issues', shipped.sri_issues, []);
check('shipped no creds', shipped.credential_locations.length === 0);
check('shipped orphan only? manifest+app referenced', shipped.orphan_assets.length === 0 || shipped.orphan_assets.every(function (f) { return /\.map$/.test(f); }));

// ---- scale: 4000 policies + 40 shards ----
var bigCfg = JSON.parse(read(VFY + '/fixtures/big-ledgers.json'));
var t0 = Date.now();
var bigClean = cleanLedgerConfig(bigCfg);
var tClean = Date.now() - t0;
t0 = Date.now();
var bigAudit = auditFinanceUi(BIGDIST_DIR);
var tAudit = Date.now() - t0;
print('SCALE clean ms=' + tClean + ' ledgers=' + bigClean.config.ledgers.length +
  ' removed=' + JSON.stringify(bigClean.removed) +
  ' dup=' + bigClean.duplicate_vouchers.length + ' cycles=' + bigClean.approval_cycles.length);
print('SCALE audit ms=' + tAudit + ' orphans=' + bigAudit.orphan_assets.length +
  ' broken=' + bigAudit.broken_refs.length + ' sri=' + bigAudit.sri_issues.length +
  ' modcycles=' + bigAudit.module_cycles.length + ' creds=' + bigAudit.credential_locations.length);
check('scale 4000 ledgers', bigClean.config.ledgers.length === 4000);
check('scale 40 chunks audited', bigAudit.orphan_assets.indexOf('orphan-root.txt') !== -1);
check('scale deep nested orphan found', bigAudit.orphan_assets.indexOf('chunks/deep/nested.mjs') !== -1);
check('scale map excluded from orphans', bigAudit.orphan_assets.indexOf('maps/extra.mjs.map') === -1);
check('scale timing clean < 350ms in jsc', tClean < 350);
check('scale timing audit < 350ms in jsc', tAudit < 350);

// ---- summary ----
print('HARNESS SUMMARY pass=' + __pass + ' fail=' + __fail);
if (__failures.length) {
  print('FAILURES:\n - ' + __failures.join('\n - '));
  quit(1);
}
print('ALL HARNESS TESTS PASSED');
