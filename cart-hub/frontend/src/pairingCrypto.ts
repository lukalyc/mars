/**
 * Pure TypeScript pairing crypto (FIPS 180-4 SHA-256 & RFC 2104 HMAC-SHA256).
 *
 * Implemented without Web Crypto `crypto.subtle` so the Driver Station page works
 * over plain HTTP (e.g. http://10.1.18.250:8080/ds), where `crypto.subtle` is undefined.
 * Wire format must match `shared/frc_match_core/http_security.py` byte-for-byte.
 */

export const PAIRING_NONCE_HEADER = "X-Team118-Pair-Nonce";
export const PAIRING_CHALLENGE_HEADER = "X-Team118-Pair-Challenge";
export const PAIRING_SIGNATURE_HEADER = "X-Team118-Pair-Signature";
export const PAIRING_BODY_SHA256_HEADER = "X-Team118-Pair-Body-Sha256";

const CART_PROOF_CONTEXT = "team118-cart-proof-v2";
const PIT_REQUEST_CONTEXT = "team118-pit-request-v2";
const PAIRING_HEX_RE = /^[0-9a-f]{32,128}$/;

const UTF8_ENCODER = new TextEncoder();

const SHA256_INIT = new Uint32Array([
  0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
]);

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

function rotr(value: number, shift: number): number {
  return (value >>> shift) | (value << (32 - shift));
}

function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 1) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

function compressBlock(
  state: Uint32Array,
  block: Uint8Array,
  offset: number,
  w: Uint32Array
): void {
  for (let i = 0; i < 16; i += 1) {
    const j = offset + i * 4;
    w[i] =
      ((block[j] << 24) |
        (block[j + 1] << 16) |
        (block[j + 2] << 8) |
        block[j + 3]) >>>
      0;
  }
  for (let i = 16; i < 64; i += 1) {
    const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
    const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
    w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
  }

  let a = state[0];
  let b = state[1];
  let c = state[2];
  let d = state[3];
  let e = state[4];
  let f = state[5];
  let g = state[6];
  let h = state[7];

  for (let i = 0; i < 64; i += 1) {
    const bigS1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
    const ch = (e & f) ^ (~e & g);
    const temp1 = (h + bigS1 + ch + SHA256_K[i] + w[i]) >>> 0;
    const bigS0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
    const maj = (a & b) ^ (a & c) ^ (b & c);
    const temp2 = (bigS0 + maj) >>> 0;

    h = g;
    g = f;
    f = e;
    e = (d + temp1) >>> 0;
    d = c;
    c = b;
    b = a;
    a = (temp1 + temp2) >>> 0;
  }

  state[0] = (state[0] + a) >>> 0;
  state[1] = (state[1] + b) >>> 0;
  state[2] = (state[2] + c) >>> 0;
  state[3] = (state[3] + d) >>> 0;
  state[4] = (state[4] + e) >>> 0;
  state[5] = (state[5] + f) >>> 0;
  state[6] = (state[6] + g) >>> 0;
  state[7] = (state[7] + h) >>> 0;
}

/**
 * Incremental FIPS 180-4 SHA-256 hasher.
 * `digest()` and `hexdigest()` finalize a copy of the state so calling them does not corrupt ongoing updates.
 */
export class Sha256 {
  private readonly state = new Uint32Array(SHA256_INIT);
  private readonly buffer = new Uint8Array(64);
  private readonly schedule = new Uint32Array(64);
  private bufferLen = 0;
  private totalBytes = 0;

  update(data: Uint8Array): this {
    let offset = 0;
    const len = data.length;
    this.totalBytes += len;

    if (this.bufferLen > 0) {
      const needed = 64 - this.bufferLen;
      if (len < needed) {
        this.buffer.set(data, this.bufferLen);
        this.bufferLen += len;
        return this;
      }
      this.buffer.set(data.subarray(0, needed), this.bufferLen);
      compressBlock(this.state, this.buffer, 0, this.schedule);
      this.bufferLen = 0;
      offset = needed;
    }

    while (offset + 64 <= len) {
      compressBlock(this.state, data, offset, this.schedule);
      offset += 64;
    }

    if (offset < len) {
      this.buffer.set(data.subarray(offset), 0);
      this.bufferLen = len - offset;
    }
    return this;
  }

  digest(): Uint8Array<ArrayBuffer> {
    const state = new Uint32Array(this.state);
    const tailLen = this.bufferLen;
    const padLen = tailLen < 56 ? 64 : 128;
    const tail = new Uint8Array(padLen);
    tail.set(this.buffer.subarray(0, tailLen), 0);
    tail[tailLen] = 0x80;

    // 64-bit big-endian bit length (exact up to 2^53 bytes)
    const highBits = Math.floor(this.totalBytes / 0x20000000) >>> 0;
    const lowBits = (this.totalBytes << 3) >>> 0;
    const view = new DataView(tail.buffer);
    view.setUint32(padLen - 8, highBits, false);
    view.setUint32(padLen - 4, lowBits, false);

    compressBlock(state, tail, 0, this.schedule);
    if (padLen === 128) {
      compressBlock(state, tail, 64, this.schedule);
    }

    const out = new Uint8Array(32);
    const outView = new DataView(out.buffer);
    for (let i = 0; i < 8; i += 1) {
      outView.setUint32(i * 4, state[i], false);
    }
    return out;
  }

  hexdigest(): string {
    return bytesToHex(this.digest());
  }
}

export function sha256Hex(data: Uint8Array | string): string {
  const bytes = typeof data === "string" ? UTF8_ENCODER.encode(data) : data;
  return new Sha256().update(bytes).hexdigest();
}

const EMPTY_BODY_SHA256 = sha256Hex(new Uint8Array(0));

export function hmacSha256Hex(key: string, message: string): string {
  const blockSize = 64;
  let keyBytes = UTF8_ENCODER.encode(key);
  if (keyBytes.length > blockSize) {
    keyBytes = new Sha256().update(keyBytes).digest();
  }

  const ipad = new Uint8Array(blockSize);
  const opad = new Uint8Array(blockSize);
  for (let i = 0; i < blockSize; i += 1) {
    const k = i < keyBytes.length ? keyBytes[i] : 0;
    ipad[i] = k ^ 0x36;
    opad[i] = k ^ 0x5c;
  }

  const msgBytes = UTF8_ENCODER.encode(message);
  const innerDigest = new Sha256().update(ipad).update(msgBytes).digest();
  return new Sha256().update(opad).update(innerDigest).hexdigest();
}

export function newPairingChallenge(): string {
  const cryptoObj = globalThis.crypto;
  if (!cryptoObj || typeof cryptoObj.getRandomValues !== "function") {
    throw new Error("Secure random generator (crypto.getRandomValues) is unavailable.");
  }
  const buf = new Uint8Array(16);
  cryptoObj.getRandomValues(buf);
  return bytesToHex(buf);
}

export function isValidPairingHex(value: string | null | undefined): boolean {
  return typeof value === "string" && PAIRING_HEX_RE.test(value);
}

export function computeCartChallengeProof(token: string, challenge: string): string {
  const trimmed = (token ?? "").trim();
  if (!trimmed || !isValidPairingHex(challenge)) {
    return "";
  }
  return hmacSha256Hex(trimmed, `${CART_PROOF_CONTEXT}\n${challenge}`);
}

export function computeRequestSignature(
  token: string,
  nonce: string,
  method: string,
  path: string,
  query = "",
  bodySha256 = EMPTY_BODY_SHA256,
  challenge = ""
): string {
  const trimmed = (token ?? "").trim();
  if (!trimmed || !isValidPairingHex(nonce)) {
    return "";
  }
  const message =
    `${PIT_REQUEST_CONTEXT}\n${nonce}\n${method.toUpperCase()}\n${path}\n${query}\n${bodySha256}\n${challenge}`;
  return hmacSha256Hex(trimmed, message);
}

export function timingSafeEqualHex(a: string | null | undefined, b: string): boolean {
  const left = (a ?? "").trim().toLowerCase();
  const right = (b ?? "").trim().toLowerCase();
  const maxLen = Math.max(left.length, right.length);
  let diff = left.length ^ right.length;
  let nonHex = 0;

  for (let i = 0; i < maxLen; i += 1) {
    const ca = i < left.length ? left.charCodeAt(i) : 0;
    const cb = i < right.length ? right.charCodeAt(i) : 0;
    diff |= ca ^ cb;
    const aOk = (ca >= 0x30 && ca <= 0x39) || (ca >= 0x61 && ca <= 0x66);
    const bOk = (cb >= 0x30 && cb <= 0x39) || (cb >= 0x61 && cb <= 0x66);
    nonHex |= (aOk ? 0 : 1) | (bOk ? 0 : 1);
  }

  return left.length > 0 && right.length > 0 && nonHex === 0 && diff === 0;
}

export function buildSingleFileMultipart(
  fieldName: string,
  fileName: string,
  fileBytes: Uint8Array,
  contentType = "application/octet-stream"
): { boundary: string; body: Uint8Array<ArrayBuffer>; bodySha256: string } {
  const safeFieldName = fieldName.replace(/["\r\n]/g, "") || "file";
  const baseName = fileName.replace(/^.*[/\\]/, "");
  const safeFileName = baseName.replace(/["\r\n/\\]/g, "").trim() || "upload.bin";
  const safeContentType = contentType.replace(/[\r\n]/g, "").trim() || "application/octet-stream";

  const boundary = `----Team118MarsDs${newPairingChallenge()}`;
  const headerBytes = UTF8_ENCODER.encode(
    `--${boundary}\r\n` +
      `Content-Disposition: form-data; name="${safeFieldName}"; filename="${safeFileName}"\r\n` +
      `Content-Type: ${safeContentType}\r\n\r\n`
  );
  const footerBytes = UTF8_ENCODER.encode(`\r\n--${boundary}--\r\n`);

  const body = new Uint8Array(headerBytes.length + fileBytes.length + footerBytes.length);
  body.set(headerBytes, 0);
  body.set(fileBytes, headerBytes.length);
  body.set(footerBytes, headerBytes.length + fileBytes.length);

  const bodySha256 = new Sha256()
    .update(headerBytes)
    .update(fileBytes)
    .update(footerBytes)
    .hexdigest();

  return { boundary, body, bodySha256 };
}
