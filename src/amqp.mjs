import crypto from "node:crypto";

export class AmqpError extends Error {
  constructor(message) {
    super(message);
    this.name = "AmqpError";
  }
}

function sha16(buf) {
  return crypto.createHash("sha256").update(buf).digest("hex").slice(0, 16);
}

export function parseAmqpStream(input) {
  const buf = Buffer.isBuffer(input) ? input : Buffer.from(input);
  if (buf.length < 8 || buf.subarray(0, 4).toString("ascii") !== "AMQP") {
    throw new AmqpError("Invalid AMQP protocol header");
  }

  const frames = [];
  const messages = [];
  let heartbeat_count = 0;
  let lastHeader = null;
  let off = 8;

  while (off + 8 <= buf.length) {
    const typeCode = buf[off];
    const channel = buf.readUInt16BE(off + 1);
    const size = buf.readUInt32BE(off + 3);
    const endPos = off + 7 + size;
    if (endPos >= buf.length) {
      throw new AmqpError("Truncated frame");
    }
    const payload = buf.subarray(off + 7, endPos);
    const index = frames.length;
    off = endPos + 1;

    if (typeCode === 1) {
      if (size < 4) throw new AmqpError("Short METHOD frame");
      frames.push({
        index,
        type: "METHOD",
        channel,
        size,
        class_id: payload.readUInt16BE(0),
        method_id: payload.readUInt16BE(2),
        arg_size: size - 4,
        sha256_prefix: sha16(payload),
      });
    } else if (typeCode === 2) {
      if (size < 14) throw new AmqpError("Short HEADER frame");
      const class_id = payload.readUInt16BE(0);
      const body_size = Number(payload.readBigUInt64BE(4));
      const flags = payload.readUInt16BE(12);
      const properties = {};
      if ((flags & 0x8000) !== 0 && payload.length > 14) {
        const len = payload[14];
        properties.content_type = payload.subarray(15, 15 + len).toString("utf8");
      }
      frames.push({
        index,
        type: "HEADER",
        channel,
        size,
        class_id,
        body_size,
        property_flags: [flags],
      });
      lastHeader = {
        channel,
        class_id,
        body_size,
        body_frames: 0,
        property_flags: [flags],
        properties,
        body_sha256_prefix: null,
        body_utf8: null,
      };
    } else if (typeCode === 3) {
      frames.push({ index, type: "BODY", channel, size, sha256_prefix: sha16(payload) });
      if (lastHeader) {
        lastHeader.body_frames += 1;
        lastHeader.body_sha256_prefix = sha16(payload);
        lastHeader.body_utf8 = payload.toString("utf8");
        messages.push(lastHeader);
        lastHeader = null;
      }
    } else if (typeCode === 8) {
      heartbeat_count += 1;
      frames.push({ index, type: "HEARTBEAT", channel, size });
    } else {
      throw new AmqpError(`Unknown frame type: ${typeCode}`);
    }
  }

  return {
    valid: true,
    protocol: { major: 0, minor: 9, revision: 1 },
    frame_count: frames.length,
    heartbeat_count,
    frames,
    messages,
  };
}
