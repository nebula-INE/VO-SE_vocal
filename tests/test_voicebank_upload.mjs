import assert from 'node:assert/strict';
import AdmZip from 'adm-zip';
import { spawn } from 'node:child_process';
import { access, readFile, rm } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';

const ROOT = process.cwd();
const VOICEBANKS = path.join(ROOT, 'temp', 'voicebanks');

function makeVoicebankZip({ otoPath, otoContents } = {}) {
  const zip = new AdmZip();
  zip.addFile('release/VoiceBank/character.txt', Buffer.from('name=VoiceBank\n'));
  zip.addFile('release/VoiceBank/Samples/a.wav', Buffer.from('RIFF-test-sample'));
  if (otoPath) zip.addFile(otoPath, otoContents);
  return zip.toBuffer();
}

function upload(port, name, archive) {
  const form = new FormData();
  form.append('file', new Blob([archive], { type: 'application/zip' }), name + '.zip');
  form.append('filename', encodeURIComponent(name + '.zip'));
  return fetch('http://127.0.0.1:' + port + '/api/py/upload-voicebank-form', {
    method: 'POST',
    body: form
  }).then(async (response) => ({
    status: response.status,
    body: await response.json()
  }));
}

async function waitForServer(child, port) {
  let stdout = '';
  let stderr = '';
  child.stdout.on('data', (chunk) => { stdout += chunk.toString(); });
  child.stderr.on('data', (chunk) => { stderr += chunk.toString(); });
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error('server exited before becoming ready\nstdout:\n' + stdout + '\nstderr:\n' + stderr);
    }
    try {
      const response = await fetch('http://127.0.0.1:' + port + '/api/py/voicebanks');
      if (response.status < 500) return { stdout, stderr };
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error('server startup timeout\nstdout:\n' + stdout + '\nstderr:\n' + stderr);
}

test('Web ZIP import indexes nested UTF-16 oto.ini and rejects archives without usable OTO entries', async (t) => {
  const suffix = '__oto_upload_' + process.pid + '_' + Date.now();
  const goodName = 'NestedBank' + suffix;
  const missingName = 'MissingOto' + suffix;
  const emptyName = 'EmptyOto' + suffix;
  const names = [goodName, missingName, emptyName];
  const port = 38000 + (process.pid % 10000);
  const child = spawn(process.execPath, ['server.js', '--port', String(port)], {
    cwd: ROOT,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, NODE_ENV: 'test', VOSE_DISABLE_VITE: '1' }
  });
  let serverStdout = '';
  let serverStderr = '';
  child.stdout.on('data', (chunk) => { serverStdout += chunk.toString(); });
  child.stderr.on('data', (chunk) => { serverStderr += chunk.toString(); });

  t.after(async () => {
    child.kill('SIGTERM');
    await Promise.all(names.map((name) =>
      rm(path.join(VOICEBANKS, name), { recursive: true, force: true })
    ));
  });

  const startup = await waitForServer(child, port);
  const utf16Oto = Buffer.concat([
    Buffer.from([0xff, 0xfe]),
    Buffer.from('a.wav=あ,0,100,0,50,20\n', 'utf16le')
  ]);
  const validArchive = makeVoicebankZip({
    otoPath: 'release/VoiceBank/Config/OTO.INI',
    otoContents: utf16Oto
  });
  const valid = await upload(port, goodName, validArchive);
  assert.equal(
    valid.status,
    200,
    JSON.stringify(valid.body) + '\n' + startup.stderr + '\nserver stdout:\n' + serverStdout + '\nserver stderr:\n' + serverStderr
  );
  assert.equal(valid.body.success, true);
  assert.equal(valid.body.data.aliasCount, 1);
  assert.equal(valid.body.data.entries[0].alias, 'あ');

  // A failed re-import must not replace a previously installed working bank.
  const failedReplacement = await upload(port, goodName, makeVoicebankZip());
  assert.equal(failedReplacement.status, 400);
  assert.deepEqual(
    await readFile(path.join(VOICEBANKS, goodName, 'release', 'VoiceBank', 'Config', 'OTO.INI')),
    utf16Oto
  );

  // A valid installed voicebank can be removed from the Web library.
  const removed = await fetch(
    'http://127.0.0.1:' + port + '/api/py/voicebanks?name=' + encodeURIComponent(goodName),
    { method: 'DELETE' }
  );
  const removedBody = await removed.json();
  assert.equal(removed.status, 200, JSON.stringify(removedBody));
  assert.equal(removedBody.success, true);
  await assert.rejects(access(path.join(VOICEBANKS, goodName)));

  const refreshedList = await fetch('http://127.0.0.1:' + port + '/api/py/voicebanks').then((r) => r.json());
  assert.equal(refreshedList.success, true);
  assert.equal(refreshedList.voicebanks.some((voicebank) => voicebank.name === goodName), false);

  // The delete route must reject traversal and leave files outside the library untouched.
  const invalidDelete = await fetch(
    'http://127.0.0.1:' + port + '/api/py/voicebanks?name=' + encodeURIComponent('../package.json'),
    { method: 'DELETE' }
  );
  assert.equal(invalidDelete.status, 400);
  assert.equal((await invalidDelete.json()).success, false);
  await access(path.join(ROOT, 'package.json'));

  const noOto = await upload(port, missingName, makeVoicebankZip());
  assert.equal(noOto.status, 400);
  assert.match(noOto.body.error, /oto\.ini/i);

  const emptyArchive = makeVoicebankZip({
    otoPath: 'release/VoiceBank/oto.ini',
    otoContents: Buffer.from('; no entries\n', 'utf8')
  });
  const empty = await upload(port, emptyName, emptyArchive);
  assert.equal(empty.status, 400);
  assert.match(
    empty.body.error,
    /alias|エイリアス|原音設定/i,
    [
      'Empty OTO upload returned an unexpected error.',
      'Response: ' + JSON.stringify(empty.body),
      'Server stdout:\n' + serverStdout,
      'Server stderr:\n' + serverStderr
    ].join('\n')
  );

  for (const name of [missingName, emptyName]) {
    await assert.rejects(access(path.join(VOICEBANKS, name)));
  }
});
