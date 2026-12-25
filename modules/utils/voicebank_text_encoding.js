import fs from 'node:fs';
import fsp from 'node:fs/promises';

function encodingFromPrefix(buffer) {
  if (buffer.length >= 2) {
    if (buffer[0] === 0xff && buffer[1] === 0xfe) return 'utf-16le';
    if (buffer[0] === 0xfe && buffer[1] === 0xff) return 'utf-16be';
  }
  if (
    buffer.length >= 3 &&
    buffer[0] === 0xef &&
    buffer[1] === 0xbb &&
    buffer[2] === 0xbf
  ) {
    return 'utf-8';
  }

  // Some editors omit the UTF-16 BOM. OTO files contain ASCII separators and
  // numeric fields, so a strong alternating-NUL pattern is a reliable hint.
  const sampleLength = Math.min(buffer.length, 4096);
  const pairCount = Math.floor(sampleLength / 2);
  if (pairCount < 3) return null;

  let evenNuls = 0;
  let oddNuls = 0;
  for (let index = 0; index < pairCount * 2; index += 1) {
    if (buffer[index] !== 0) continue;
    if (index % 2 === 0) evenNuls += 1;
    else oddNuls += 1;
  }

  const evenRatio = evenNuls / pairCount;
  const oddRatio = oddNuls / pairCount;
  if (oddRatio >= 0.2 && oddRatio >= evenRatio * 3) return 'utf-16le';
  if (evenRatio >= 0.2 && evenRatio >= oddRatio * 3) return 'utf-16be';
  return null;
}

export function decodeVoicebankTextBuffer(value) {
  const buffer = Buffer.isBuffer(value) ? value : Buffer.from(value || []);
  const hintedEncoding = encodingFromPrefix(buffer);
  if (hintedEncoding) {
    return new TextDecoder(hintedEncoding).decode(buffer);
  }

  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(buffer);
  } catch {
    // UTAU voicebanks commonly store oto.ini and prefix.map as CP932.
    return new TextDecoder('shift-jis').decode(buffer);
  }
}

export async function detectVoicebankTextEncoding(filePath) {
  const handle = await fsp.open(filePath, 'r');
  let prefix;
  try {
    prefix = Buffer.alloc(4096);
    const { bytesRead } = await handle.read(prefix, 0, prefix.length, 0);
    prefix = prefix.subarray(0, bytesRead);
  } finally {
    await handle.close();
  }

  const hintedEncoding = encodingFromPrefix(prefix);
  if (hintedEncoding) return hintedEncoding;

  const utf8Decoder = new TextDecoder('utf-8', { fatal: true });
  try {
    for await (const chunk of fs.createReadStream(filePath)) {
      utf8Decoder.decode(chunk, { stream: true });
    }
    utf8Decoder.decode();
    return 'utf-8';
  } catch {
    return 'shift-jis';
  }
}
