export class McpRouterError extends Error {
  constructor(message) {
    super(message);
    this.name = "McpRouterError";
  }
}

const hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

// JSON-RPC 2.0: an id MUST be a String, a Number, or NULL. NULL is reserved for
// error replies to unidentifiable requests, so it is never a valid request id.
// Numbers SHOULD NOT carry a fractional part.
function isValidId(id) {
  return typeof id === "string" || (typeof id === "number" && Number.isInteger(id));
}

// String and numeric ids are separate namespaces: "1" !== 1.
function idKey(id) {
  if (typeof id === "string") return `s:${id}`;
  if (typeof id === "number" && Number.isInteger(id)) return `n:${id}`;
  return null;
}

function errorResponse(id, code, message) {
  return { jsonrpc: "2.0", id: isValidId(id) ? id : null, error: { code, message } };
}

// Method -> server capability that MUST be declared during initialize.
const CAPABILITY_FOR = {
  "tools/list": "tools",
  "tools/call": "tools",
  "resources/list": "resources",
  "resources/templates/list": "resources",
  "resources/read": "resources",
  "resources/subscribe": "resources",
  "prompts/list": "prompts",
  "prompts/get": "prompts",
  "logging/setLevel": "logging",
  "completion/complete": "completions",
};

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
  const prompts = Array.isArray(srv.prompts) ? srv.prompts : [];
  const toolsMap = new Map(tools.map((t) => [t.name, t]));
  const resourcesMap = new Map(resources.map((r) => [r.uri, r]));
  const promptsMap = new Map(prompts.map((p) => [p.name, p]));
  const capabilities = isPlainObject(srv.capabilities) ? srv.capabilities : {};
  const supported = Array.isArray(srv.supported_versions) && srv.supported_versions.length
    ? srv.supported_versions
    : ["2025-03-26"];
  const holdInitialize = srv.hold_initialize === true;

  const hasCapability = (cap) =>
    hasOwn(capabilities, cap) && capabilities[cap] !== null && capabilities[cap] !== false;

  // MCP 2025-03-26 lifecycle: uninitialized -> initializing -> ready.
  let phase = "uninitialized";
  let negotiatedVersion = null;
  let initializeRequestKey = null;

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
  const cancellations = [];
  const droppedResponses = [];
  const protocolViolations = [];

  // Requests awaiting a backend response, keyed by typed id.
  const outstanding = new Map();
  // Cancelled requests: a later backend response for one is a race loser.
  const cancelledKeys = new Set();
  // Requests that already finished (answered, rejected, or forwarded).
  const completedKeys = new Set();

  const addViolation = (idx, kind) => {
    protocolViolations.push({ event_index: idx, kind });
    counts.protocol_violations += 1;
  };

  const emit = (idx, emitted) => {
    counts.responses += 1;
    outputs.push({ event_index: idx, emitted });
  };

  function handleNotification(msg, idx) {
    if (msg.method === "notifications/initialized") {
      if (phase === "uninitialized") {
        addViolation(idx, "premature_initialized");
      } else if (phase === "initializing" && !holdInitialize) {
        phase = "ready";
        if (initializeRequestKey) completedKeys.add(initializeRequestKey);
      }
      // Duplicates once ready are ignored silently.
      return;
    }

    if (msg.method === "notifications/cancelled") {
      const params = isPlainObject(msg.params) ? msg.params : {};
      const rawId = hasOwn(params, "requestId")
        ? params.requestId
        : hasOwn(params, "id")
          ? params.id
          : undefined;
      let status;
      if (!isValidId(rawId)) {
        status = "ignored_invalid";
      } else {
        const key = idKey(rawId);
        if (phase === "initializing" && key === initializeRequestKey) {
          // MCP: clients SHOULD NOT cancel the initialize request.
          status = "rejected_initialize";
          addViolation(idx, "cancel_initialize");
        } else if (outstanding.has(key)) {
          outstanding.delete(key);
          cancelledKeys.add(key);
          status = "cancelled";
        } else if (cancelledKeys.has(key)) {
          status = "ignored_already_cancelled";
        } else if (completedKeys.has(key)) {
          status = "ignored_completed";
        } else {
          status = "ignored_unknown";
        }
      }
      cancellations.push({
        event_index: idx,
        request_id: rawId === undefined ? null : rawId,
        status,
      });
      return;
    }
    // notifications/progress and all other notifications stay silent.
  }

  function routeRequest(msg, idx) {
    counts.requests += 1;
    const key = idKey(msg.id);

    if (msg.method === "initialize") {
      if (phase !== "uninitialized") {
        counts.protocol_errors += 1;
        completedKeys.add(key);
        return errorResponse(msg.id, -32600, "Session already initialized");
      }
      const params = isPlainObject(msg.params) ? msg.params : {};
      const requested = typeof params.protocolVersion === "string" ? params.protocolVersion : null;
      negotiatedVersion = requested && supported.includes(requested) ? requested : supported[0];
      initializeRequestKey = key;
      phase = "initializing";
      return {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          protocolVersion: negotiatedVersion,
          capabilities,
          serverInfo: { name: srv.name ?? "mcp-server", version: srv.version ?? "1.0.0" },
        },
      };
    }

    // Lifecycle gate: nothing but initialize may be routed before ready.
    if (phase !== "ready") {
      counts.protocol_errors += 1;
      completedKeys.add(key);
      return errorResponse(msg.id, -32002, "Server not initialized");
    }

    // Capability gate: the server must have declared the feature.
    const requiredCapability = CAPABILITY_FOR[msg.method];
    if (requiredCapability && !hasCapability(requiredCapability)) {
      counts.protocol_errors += 1;
      completedKeys.add(key);
      return errorResponse(msg.id, -32601, `Capability not declared: ${requiredCapability}`);
    }

    if (msg.method === "ping") {
      completedKeys.add(key);
      return { jsonrpc: "2.0", id: msg.id, result: {} };
    }

    if (msg.method === "tools/list") {
      completedKeys.add(key);
      return {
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
    }

    if (msg.method === "tools/call") {
      const params = isPlainObject(msg.params) ? msg.params : {};
      const tool = toolsMap.get(params.name);
      if (!tool) {
        counts.protocol_errors += 1;
        completedKeys.add(key);
        return errorResponse(msg.id, -32602, "Unknown tool");
      }
      if (tool.mode === "pending") {
        // Gateway holds this until the backend answers or the client cancels.
        outstanding.set(key, { isToolCall: true });
        return null;
      }
      const isError = tool.mode === "tool_error";
      if (isError) counts.tool_errors += 1;
      completedKeys.add(key);
      return {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          content: [{ type: "text", text: String(tool.output ?? "ok") }],
          isError,
        },
      };
    }

    if (msg.method === "resources/list") {
      completedKeys.add(key);
      return {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          resources: resources.map((r) => ({
            uri: r.uri,
            name: r.name ?? "",
            mimeType: r.mimeType ?? "text/plain",
          })),
        },
      };
    }

    if (msg.method === "resources/read") {
      const params = isPlainObject(msg.params) ? msg.params : {};
      const res = resourcesMap.get(params.uri);
      completedKeys.add(key);
      if (!res) {
        counts.protocol_errors += 1;
        return errorResponse(msg.id, -32002, "Resource not found");
      }
      return {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          contents: [
            { uri: res.uri, mimeType: res.mimeType ?? "text/plain", text: res.text ?? "" },
          ],
        },
      };
    }

    if (msg.method === "prompts/list") {
      completedKeys.add(key);
      return {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          prompts: prompts.map((p) => ({ name: p.name, description: p.description ?? "" })),
        },
      };
    }

    if (msg.method === "prompts/get") {
      const params = isPlainObject(msg.params) ? msg.params : {};
      const prompt = promptsMap.get(params.name);
      completedKeys.add(key);
      if (!prompt) {
        counts.protocol_errors += 1;
        return errorResponse(msg.id, -32602, "Unknown prompt");
      }
      return {
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          description: prompt.description ?? "",
          messages: [{ role: "user", content: { type: "text", text: String(prompt.text ?? "") } }],
        },
      };
    }

    counts.protocol_errors += 1;
    completedKeys.add(key);
    return errorResponse(msg.id, -32601, "Method not found");
  }

  // Returns a response object, or null when the message is silent.
  function processClientMessage(msg, idx) {
    if (!isPlainObject(msg)) {
      counts.protocol_errors += 1;
      return errorResponse(null, -32600, "Invalid Request");
    }

    const method = msg.method;
    const jsonrpcOk = msg.jsonrpc === "2.0";
    const hasId = hasOwn(msg, "id");

    if (!hasId) {
      // A notification is a request object *without* an id member.
      if (!jsonrpcOk || typeof method !== "string") {
        counts.protocol_errors += 1;
        return null; // never reply to an id-less message
      }
      counts.notifications += 1;
      handleNotification(msg, idx);
      return null;
    }

    // An explicit id member must be a string or integer; null is NOT a notification.
    if (!isValidId(msg.id)) {
      counts.protocol_errors += 1;
      return errorResponse(null, -32600, "Invalid Request");
    }
    if (!jsonrpcOk) {
      counts.protocol_errors += 1;
      return errorResponse(msg.id, -32600, "Invalid Request");
    }
    if (typeof method !== "string") {
      counts.protocol_errors += 1;
      return errorResponse(msg.id, -32600, "Invalid Request");
    }
    if (msg.params !== undefined && !isPlainObject(msg.params) && !Array.isArray(msg.params)) {
      counts.protocol_errors += 1;
      return errorResponse(msg.id, -32602, "Invalid params");
    }
    return routeRequest(msg, idx);
  }

  function malformedReason(resp) {
    if (!isPlainObject(resp)) return "not_an_object";
    if (resp.jsonrpc !== "2.0") return "bad_jsonrpc";
    if (!hasOwn(resp, "id") || !isValidId(resp.id)) return "bad_id";
    const hasResult = hasOwn(resp, "result");
    const hasError = hasOwn(resp, "error");
    if (hasResult && hasError) return "result_and_error";
    if (!hasResult && !hasError) return "missing_result_and_error";
    if (hasError) {
      if (!isPlainObject(resp.error)) return "bad_error_object";
      if (!Number.isInteger(resp.error.code)) return "bad_error_code";
      if (typeof resp.error.message !== "string") return "bad_error_message";
    }
    return null;
  }

  function processBackendResponse(resp, idx) {
    const reason = malformedReason(resp);
    if (reason) {
      addViolation(idx, "malformed_response");
      return;
    }
    const key = idKey(resp.id);
    if (cancelledKeys.has(key) && !outstanding.has(key)) {
      // Cancellation raced the in-flight reply: drop the stale response.
      counts.dropped_responses += 1;
      droppedResponses.push({ event_index: idx, id: resp.id });
      return;
    }
    const info = outstanding.get(key);
    if (info) {
      outstanding.delete(key);
      completedKeys.add(key);
      if (info.isToolCall && isPlainObject(resp.result) && resp.result.isError === true) {
        counts.tool_errors += 1;
      }
      emit(idx, resp);
      return;
    }
    // Well-formed response matching no in-flight request.
    addViolation(idx, "unmatched_response");
  }

  for (let idx = 0; idx < session.events.length; idx++) {
    const ev = session.events[idx];
    if (!ev || typeof ev !== "object" || Array.isArray(ev)) {
      throw new McpRouterError(`Event #${idx} must be an object`);
    }
    const type = ev.type ?? "client_message";

    if (type === "backend_response") {
      processBackendResponse(ev.response, idx);
      continue;
    }

    let payload;
    if (typeof ev.raw === "string") {
      try {
        payload = JSON.parse(ev.raw);
      } catch {
        counts.protocol_errors += 1;
        emit(idx, { jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
        continue;
      }
    } else {
      payload = ev.payload;
    }

    if (Array.isArray(payload)) {
      if (payload.length === 0) {
        // JSON-RPC 2.0: an empty batch yields one Invalid Request response.
        counts.protocol_errors += 1;
        emit(idx, errorResponse(null, -32600, "Invalid Request"));
        continue;
      }
      const batchResponses = [];
      for (const item of payload) {
        const response = processClientMessage(item, idx);
        if (response) batchResponses.push(response);
      }
      if (batchResponses.length > 0) {
        // A batch made up only of notifications stays silent.
        counts.responses += batchResponses.length;
        outputs.push({ event_index: idx, emitted: batchResponses });
      }
      continue;
    }

    const response = processClientMessage(payload, idx);
    if (response) emit(idx, response);
  }

  return {
    valid: true,
    session_id: session.session_id,
    final_phase: phase,
    negotiated_version: negotiatedVersion,
    outputs,
    counts,
    cancellations,
    dropped_responses: droppedResponses,
    protocol_violations: protocolViolations,
  };
}
