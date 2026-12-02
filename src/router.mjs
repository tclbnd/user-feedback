export class McpRouterError extends Error {
  constructor(message) {
    super(message);
    this.name = "McpRouterError";
  }
}

export function auditMcpSession(session) {
  if (!session || typeof session !== "object" || Array.isArray(session)) {
    throw new McpRouterError("Session must be a JSON object");
  }
  if (typeof session.session_id !== "string" || !session.session_id) {
    throw new McpRouterError("Missing or invalid session_id");
  }
  if (!session.server || typeof session.server !== "object") {
    throw new McpRouterError("Missing or invalid server config");
  }
  if (!Array.isArray(session.events)) {
    throw new McpRouterError("Missing or invalid events array");
  }

  const srv = session.server;
  const tools = Array.isArray(srv.tools) ? srv.tools : [];
  const resources = Array.isArray(srv.resources) ? srv.resources : [];
  const toolsMap = new Map(tools.map((t) => [t.name, t]));
  const resourcesMap = new Map(resources.map((r) => [r.uri, r]));
  const capabilities = srv.capabilities && typeof srv.capabilities === "object" ? srv.capabilities : {};
  const supported = Array.isArray(srv.supported_versions) && srv.supported_versions.length
    ? srv.supported_versions
    : ["2025-03-26"];

  let phase = "ready";
  let negotiatedVersion = null;
  const outputs = [];
  const counts = {
    requests: 0,
    notifications: 0,
    responses: 0,
    protocol_errors: 0,
    tool_errors: 0,
    dropped_responses: 0,
    protocol_violations: 0,
  };

  for (let idx = 0; idx < session.events.length; idx++) {
    const ev = session.events[idx];
    if (!ev || typeof ev !== "object") throw new McpRouterError(`Event #${idx} must be an object`);
    const type = ev.type ?? "client_message";
    if (type === "backend_response") {
      if (ev.response) {
        counts.responses += 1;
        outputs.push({ event_index: idx, emitted: ev.response });
      }
      continue;
    }
    const msg = typeof ev.raw === "string" ? JSON.parse(ev.raw) : ev.payload;
    if (!msg || typeof msg !== "object" || Array.isArray(msg)) continue;
    if (msg.id === undefined || msg.id === null) {
      counts.notifications += 1;
      continue;
    }
    counts.requests += 1;
    let emitted = null;
    if (msg.method === "initialize") {
      negotiatedVersion = msg.params?.protocolVersion ?? supported[0];
      emitted = {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          protocolVersion: negotiatedVersion,
          capabilities,
          serverInfo: { name: srv.name ?? "mcp-server", version: srv.version ?? "1.0.0" },
        },
      };
    } else if (msg.method === "ping") {
      emitted = { jsonrpc: "2.0", id: msg.id, result: {} };
    } else if (msg.method === "tools/list") {
      emitted = {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          tools: tools.map((t) => ({
            name: t.name,
            description: t.description ?? "",
            inputSchema: t.inputSchema ?? { type: "object" },
          })),
        },
      };
    } else if (msg.method === "tools/call") {
      const tool = toolsMap.get(msg.params?.name);
      if (!tool) {
        counts.protocol_errors += 1;
        emitted = { jsonrpc: "2.0", id: msg.id, error: { code: -32602, message: "Unknown tool" } };
      } else {
        emitted = {
          jsonrpc: "2.0",
          id: msg.id,
          result: {
            content: [{ type: "text", text: String(tool.output ?? "ok") }],
            isError: tool.mode === "tool_error",
          },
        };
      }
    } else if (msg.method === "resources/read") {
      const res = resourcesMap.get(msg.params?.uri);
      emitted = res
        ? { jsonrpc: "2.0", id: msg.id, result: { contents: [{ uri: res.uri, mimeType: res.mimeType ?? "text/plain", text: res.text ?? "" }] } }
        : { jsonrpc: "2.0", id: msg.id, error: { code: -32002, message: "Resource not found" } };
    } else {
      counts.protocol_errors += 1;
      emitted = { jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: "Method not found" } };
    }
    if (emitted) {
      counts.responses += 1;
      outputs.push({ event_index: idx, emitted });
    }
  }

  return {
    valid: true,
    session_id: session.session_id,
    final_phase: phase,
    negotiated_version: negotiatedVersion,
    outputs,
    counts,
    cancellations: [],
    dropped_responses: [],
    protocol_violations: [],
  };
}
