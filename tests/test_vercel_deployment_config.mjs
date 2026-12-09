import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const vercelIgnore = readFileSync(new URL('../.vercelignore', import.meta.url), 'utf8');
const ignoredPaths = new Set(
  vercelIgnore
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith('#')),
);

test('Vercel excludes the native Desktop Python entrypoint and its dependencies', () => {
  for (const path of [
    'main.py',
    'requirements.txt',
    'requirements-desktop.txt',
    'requirements-runtime.txt',
    'requirements-training.txt',
    'pyproject.toml',
    'vose_pro.spec',
    'render_cli.py',
  ]) {
    assert.ok(ignoredPaths.has(path), `.vercelignore must exclude ${path}`);
  }
});

test('Vercel keeps the Node.js Web application and browser assets deployable', () => {
  for (const path of [
    'server.js',
    'package.json',
    'assets/src/App.tsx',
    'assets/src/utils/googleDriveAuth.js',
    'assets/src/utils/googleDriveClient.js',
  ]) {
    assert.equal(ignoredPaths.has(path), false, `.vercelignore must not exclude ${path}`);
  }
});
