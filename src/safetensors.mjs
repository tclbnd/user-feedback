import { createHash } from "node:crypto";

export class SafetensorsError extends Error {
  constructor(message) {
    super(message);
    this.name = "SafetensorsError";
  }
}

export function inspectSafetensors(input, options = {}) {
  const buf = Buffer.isBuffer(input) ? input : Buffer.from(input);
  const previewLimit = options.previewLimit ?? 8;
  if (buf.length < 8) {
    throw new SafetensorsError("Input shorter than 8 bytes");
  }
  const headerSize = Number(buf.readBigUInt64LE(0));
  const headerText = buf.subarray(8, 8 + headerSize).toString("utf8");
  const parsed = JSON.parse(headerText);
  const dataBuf = buf.subarray(8 + headerSize);

  const metadata = parsed.__metadata__ && typeof parsed.__metadata__ === "object" ? parsed.__metadata__ : {};
  const tensors = [];

  for (const [name, info] of Object.entries(parsed)) {
    if (name === "__metadata__") continue;
    if (info.dtype !== "F32") {
      throw new SafetensorsError(`Unsupported dtype "${info.dtype}" for tensor "${name}"`);
    }
    const [begin, end] = info.data_offsets;
    const slice = dataBuf.subarray(begin, end);
    const count = info.shape.reduce((a, b) => a * b, 1);
    const dv = new DataView(slice.buffer, slice.byteOffset, slice.byteLength);
    const preview = [];
    for (let i = 0; i < Math.min(count, previewLimit); i++) {
      preview.push(dv.getFloat32(i * 4, true));
    }
    const sha256_prefix = createHash("sha256").update(slice).digest("hex").slice(0, 16);
    tensors.push({
      name,
      dtype: info.dtype,
      shape: info.shape,
      element_count: count,
      data_offsets: [begin, end],
      byte_size: slice.length,
      sha256_prefix,
      preview,
      f32_crc32: "",
    });
  }

  return {
    valid: true,
    header_size: headerSize,
    data_size: dataBuf.length,
    metadata,
    tensor_count: tensors.length,
    tensors,
  };
}
