// API 客户端：统一解析后端错误体 {"detail": "中文提示", "code": "..."}，
// 也兼容 FastAPI 未经过统一 handler 时的嵌套形态 {"detail": {"detail": ..., "code": ...}}。

export class ApiError extends Error {
  constructor(message, { status = 0, code = "", body = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

const DEFAULT_DETAILS = {
  400: "请求不合法",
  401: "未登录或未报名",
  403: "无权限",
  404: "不存在",
  405: "方法不允许",
  409: "状态冲突，请刷新后重试",
  413: "内容过大",
  429: "请求过于频繁，请稍后再试",
  500: "服务器内部错误",
};

const DEFAULT_CODES = {
  400: "bad_request",
  401: "unauthorized",
  403: "forbidden",
  404: "not_found",
  405: "method_not_allowed",
  409: "state_conflict",
  413: "payload_too_large",
  429: "rate_limited",
  500: "internal_error",
};

export function defaultDetailForStatus(status) {
  return DEFAULT_DETAILS[status] || "请求失败";
}

export function defaultCodeForStatus(status) {
  return DEFAULT_CODES[status] || "error";
}

/** Extract {detail, code} from an error response body (object, nested, or string). */
export function parseErrorBody(body, status = 0) {
  let detail = "";
  let code = "";
  if (body && typeof body === "object") {
    const raw = body.detail;
    if (raw && typeof raw === "object" && !Array.isArray(raw)) {
      if (typeof raw.detail === "string") detail = raw.detail;
      if (typeof raw.code === "string") code = raw.code;
    } else if (typeof raw === "string") {
      detail = raw;
    } else if (Array.isArray(raw) && raw.length && typeof raw[0] === "object" && raw[0]) {
      const first = raw[0];
      if (typeof first.msg === "string") detail = `请求参数不合法：${first.msg}`;
    }
    if (!code && typeof body.code === "string") code = body.code;
  } else if (typeof body === "string" && body.trim() && !/^<(!doctype|html)/i.test(body.trim())) {
    detail = body.trim();
  }
  if (!detail) detail = defaultDetailForStatus(status);
  return { detail, code: code || defaultCodeForStatus(status) };
}

export function errorMessage(err) {
  if (err instanceof ApiError) return err.message;
  if (err && typeof err.message === "string" && err.message) return err.message;
  return "操作失败，请稍后重试";
}

/**
 * Low-level fetch wrapper.
 * - json: plain object -> JSON.stringify + Content-Type application/json
 * - form: FormData -> sent as-is (browser sets multipart boundary)
 * - returns parsed JSON (or null for empty 2xx body)
 * - throws ApiError with Chinese detail + HTTP status + backend code.
 */
export async function request(path, { method = "GET", json, form, headers = {} } = {}) {
  const opts = {
    method,
    credentials: "same-origin",
    headers: { Accept: "application/json", ...headers },
  };
  if (json !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(json);
  } else if (form !== undefined) {
    opts.body = form;
  }

  let resp;
  try {
    resp = await fetch(path, opts);
  } catch (_err) {
    throw new ApiError("网络异常，请检查网络后重试", { status: 0, code: "network_error" });
  }

  let text = "";
  try {
    text = await resp.text();
  } catch (_err) {
    text = "";
  }

  let body = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch (_err) {
      body = text;
    }
  }

  if (!resp.ok) {
    const { detail, code } = parseErrorBody(body, resp.status);
    throw new ApiError(detail, { status: resp.status, code, body });
  }

  if (body === null) return null;
  if (typeof body !== "object") {
    throw new ApiError("服务器返回异常，请稍后重试", { status: resp.status, code: "bad_response", body });
  }
  return body;
}

export const api = {
  request,
  get(path) {
    return request(path, { method: "GET" });
  },
  post(path, json) {
    return request(path, { method: "POST", json: json === undefined ? {} : json });
  },
  put(path, json) {
    return request(path, { method: "PUT", json: json === undefined ? {} : json });
  },
  postForm(path, form) {
    return request(path, { method: "POST", form });
  },
};
