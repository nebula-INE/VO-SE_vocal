import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import test from 'node:test';

const attributes = readFileSync(new URL('../.gitattributes', import.meta.url), 'utf8');
const modelPointer = new URL('../models/bigvgan/bigvgan_generator.onnx.data', import.meta.url);
const modelWorkflow = readFileSync(
  new URL('../.github/workflows/onnx_export.yml', import.meta.url),
  'utf8',
);

test('Web repository checkout does not require Git LFS model smudging', () => {
  assert.doesNotMatch(attributes, /filter=lfs/);
  assert.equal(
    existsSync(modelPointer),
    false,
    'The BigVGAN LFS pointer must not be stored in the source checkout.',
  );
});

test('BigVGAN model workflow archives external model files without committing them', () => {
  assert.match(modelWorkflow, /actions\/upload-artifact@v4/);
  assert.match(modelWorkflow, /retention-days: 30/);
  assert.doesNotMatch(modelWorkflow, /git lfs track/);
  assert.doesNotMatch(modelWorkflow, /git push/);
  assert.doesNotMatch(modelWorkflow, /git add models\/bigvgan/);
});
