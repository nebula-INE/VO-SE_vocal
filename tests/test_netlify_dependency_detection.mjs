import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import test from 'node:test';

const rootRequirements = new URL('../requirements.txt', import.meta.url);
const desktopRequirements = new URL('../requirements-desktop.txt', import.meta.url);
const netlifyConfig = readFileSync(new URL('../netlify.toml', import.meta.url), 'utf8');

test('Netlify does not discover the native Desktop requirements manifest at repository root', () => {
  assert.equal(
    existsSync(rootRequirements),
    false,
    'A root requirements.txt triggers Netlify Python dependency installation.',
  );
  assert.equal(
    existsSync(desktopRequirements),
    true,
    'Desktop Python dependencies must remain available to native build workflows.',
  );
});

test('Netlify builds the Node/Vite Web app and publishes its output', () => {
  assert.match(netlifyConfig, /command\s*=\s*"npm run build"/);
  assert.match(netlifyConfig, /publish\s*=\s*"dist"/);
});
