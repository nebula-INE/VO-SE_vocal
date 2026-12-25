import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {
  decodeVoicebankTextBuffer,
  detectVoicebankTextEncoding
} from '../modules/utils/voicebank_text_encoding.js';

function toUtf16Be(value) {
  const littleEndian = Buffer.from(value, 'utf16le');
  const bigEndian = Buffer.from(littleEndian);
  for (let index = 0; index + 1 < bigEndian.length; index += 2) {
    const first = bigEndian[index];
    bigEndian[index] = bigEndian[index + 1];
    bigEndian[index + 1] = first;
  }
  return bigEndian;
}

test('voicebank text decoding recognizes UTF-8 and BOM-marked UTF-16 OTO files', async () => {
  const directory = await mkdtemp(path.join(os.tmpdir(), 'vose-oto-encoding-'));
  try {
    const source = 'a.wav=あ,0,100,0,50,20\r\n';
    const utf8Path = path.join(directory, 'utf8-oto.ini');
    const utf16lePath = path.join(directory, 'utf16le-oto.ini');
    const utf16bePath = path.join(directory, 'utf16be-oto.ini');

    await writeFile(utf8Path, Buffer.from(source, 'utf8'));
    await writeFile(
      utf16lePath,
      Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(source, 'utf16le')])
    );
    await writeFile(
      utf16bePath,
      Buffer.concat([Buffer.from([0xfe, 0xff]), toUtf16Be(source)])
    );

    assert.equal(await detectVoicebankTextEncoding(utf8Path), 'utf-8');
    assert.equal(await detectVoicebankTextEncoding(utf16lePath), 'utf-16le');
    assert.equal(await detectVoicebankTextEncoding(utf16bePath), 'utf-16be');

    for (const filePath of [utf8Path, utf16lePath, utf16bePath]) {
      const decoded = decodeVoicebankTextBuffer(await readFile(filePath));
      assert.equal(decoded, source);
      assert.ok(decoded.includes('a.wav=あ'));
      assert.ok(!decoded.includes('\u0000'));
    }
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test('voicebank text decoding detects BOM-less UTF-16 with an ASCII OTO structure', () => {
  const source = 'a.wav=あ,0,100,0,50,20\n';
  const littleEndian = Buffer.from(source, 'utf16le');
  assert.equal(decodeVoicebankTextBuffer(littleEndian), source);
});
