import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { auditViewerRelease, cleanStudies } from '../medguard.mjs';

test('净化影像检查的链接、检查模态和批注', () => {
  const report = cleanStudies({ studies: [{
    studyId: 'reading-ct-01', hospital: '海棠医学中心',
    dicomEndpointUrl: 'https://dicom.haitang-imaging.example/dicomweb',
    shareUrl: '/studies/reading-ct-01/share',
    viewerUrl: 'http://viewer.haitang-imaging.example/open',
    allowedModalities: [' ct ', 'MR', 'CT', 'wrong'],
    annotationHtml: '<p>肺窗待复核</p><script>/* 空白示例 */</script>',
  }] });
  const [study] = report.config.studies;
  assert.equal(report.removed.addresses, 1);
  assert.equal(report.removed.modalities, 1);
  assert.equal(study.shareUrl, '/studies/reading-ct-01/share');
  assert.equal(study.annotationHtml, '<p>肺窗待复核</p>');
  assert.deepEqual(study.allowedModalities, ['CT', 'MR']);
  assert.ok(!Object.hasOwn(study, 'viewerUrl'));
});

test('审核影像窗宽插件的示例发布目录', () => {
  const directory = fileURLToPath(new URL('../examples/viewer-release/', import.meta.url));
  const report = auditViewerRelease(directory);
  assert.equal(report.ok, true);
  assert.deepEqual(report.broken_refs, []);
  assert.deepEqual(report.sri_issues, []);
});
