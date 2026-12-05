/**
 * ProductRank AI API Client
 * 
 * Handles HTTP communication with the Python FastAPI backend.
 * Automatically injects Shopify App Bridge Session Tokens (JWT)
 * and target shop domain headers.
 */

export function getBaseUrl() {
  if (typeof window !== "undefined" && window.__API_BASE_URL) {
    return String(window.__API_BASE_URL).replace(/\/+$/, "");
  }
  if (
    typeof window !== "undefined" &&
    window.location?.origin &&
    window.location.origin !== "null" &&
    !window.location.origin.startsWith("file:")
  ) {
    return "";
  }
  const envUrl =
    (typeof import.meta !== "undefined" && import.meta.env?.VITE_API_URL) ||
    "http://127.0.0.1:8000";
  return String(envUrl).replace(/\/+$/, "");
}

function getShopDomain() {
  if (typeof window === "undefined") return "";
  const params = new URLSearchParams(window.location.search);
  const shopParam = params.get("shop");
  if (shopParam) return shopParam;

  if (window.shopify?.config?.shop) {
    return window.shopify.config.shop;
  }

  if (window.__SHOPIFY_DEV_HOST) {
    try {
      const url = new URL(window.__SHOPIFY_DEV_HOST);
      return url.hostname;
    } catch {
      // ignore
    }
  }
  return "";
}

/**
 * Always retrieve a fresh Shopify App Bridge v4 session token on demand.
 * Never cache session tokens or persist them across requests.
 */
async function getSessionToken() {
  if (typeof window === "undefined") return null;

  try {
    if (window.shopify && typeof window.shopify.idToken === "function") {
      const token = await window.shopify.idToken();
      if (token) {
        return token;
      }
    }
  } catch (err) {
    console.warn("[ProductRank AI] Error fetching App Bridge idToken:", err);
  }

  // Fallback for standalone/local unit test harnesses when App Bridge is unavailable
  if (window.__DEV_SESSION_TOKEN) {
    return window.__DEV_SESSION_TOKEN;
  }

  return null;
}

function isSafeAuthRetryMethod(method) {
  const upper = String(method || "GET").toUpperCase();
  return upper === "GET" || upper === "HEAD";
}

function resolveApiUrl(endpoint, params) {
  const base = getBaseUrl();
  let url;
  if (endpoint.startsWith("http")) {
    url = endpoint;
  } else {
    const cleanEndpoint = endpoint.startsWith("/") ? endpoint : `/${endpoint}`;
    const cleanPrefix = cleanEndpoint.startsWith("/api/v1") ? cleanEndpoint : `/api/v1${cleanEndpoint}`;
    url = `${base}${cleanPrefix}`;
  }

  if (params) {
    const searchParams = new URLSearchParams();
    Object.entries(params).forEach(([key, val]) => {
      if (val !== undefined && val !== null && val !== "") {
        searchParams.append(key, String(val));
      }
    });
    const queryString = searchParams.toString();
    if (queryString) {
      url += (url.includes("?") ? "&" : "?") + queryString;
    }
  }
  return url;
}

async function fetchWithFreshTokenAndRetry({
  url,
  method = "GET",
  baseHeaders = {},
  body,
  customConfig = {},
  timeoutMs = 95000,
  allowAuthRetry = false,
}) {
  const externalSignal = customConfig.signal;
  const hasExplicitAuthHeader = Boolean(baseHeaders.Authorization || baseHeaders.authorization);
  const canRetry401 =
    !hasExplicitAuthHeader && (isSafeAuthRetryMethod(method) || Boolean(allowAuthRetry));

  const runAttempt = async () => {
    const reqHeaders = { ...baseHeaders };
    if (!hasExplicitAuthHeader) {
      const token = await getSessionToken();
      if (token) {
        reqHeaders["Authorization"] = `Bearer ${token}`;
      }
    }

    const controller =
      typeof AbortController !== "undefined" && (timeoutMs > 0 || externalSignal)
        ? new AbortController()
        : null;
    const onExternalAbort = () => controller?.abort(externalSignal?.reason);
    if (externalSignal && controller) {
      if (externalSignal.aborted) {
        controller.abort(externalSignal.reason);
      } else {
        externalSignal.addEventListener("abort", onExternalAbort, { once: true });
      }
    }
    const timeoutId =
      controller && timeoutMs > 0
        ? setTimeout(() => controller.abort("timeout"), timeoutMs)
        : null;

    const config = {
      method,
      headers: reqHeaders,
      ...customConfig,
      ...(controller ? { signal: controller.signal } : {}),
    };

    if (body) {
      config.body = body instanceof FormData ? body : JSON.stringify(body);
    }

    try {
      return await fetch(url, config);
    } finally {
      if (timeoutId) clearTimeout(timeoutId);
      if (externalSignal) externalSignal.removeEventListener("abort", onExternalAbort);
    }
  };

  let response = await runAttempt();
  if (
    response.status === 401 &&
    canRetry401 &&
    !externalSignal?.aborted &&
    typeof window !== "undefined" &&
    typeof window.shopify?.idToken === "function"
  ) {
    try {
      response = await runAttempt();
    } catch (retryErr) {
      if (retryErr === "timeout" || retryErr?.name === "AbortError") {
        throw retryErr;
      }
    }
  }
  return response;
}

export async function apiClient(endpoint, options = {}) {
  const {
    method = "GET",
    body,
    headers = {},
    params,
    timeoutMs = 95000,
    allowAuthRetry = false,
    requestLabel = "",
    ...customConfig
  } = options;

  const url = resolveApiUrl(endpoint, params);
  const externalSignal = customConfig.signal;

  const baseHeaders = {
    "Accept": "application/json",
    ...headers,
  };

  if (body && !(body instanceof FormData)) {
    baseHeaders["Content-Type"] = "application/json";
  }

  const shopDomain = getShopDomain();
  if (shopDomain && !baseHeaders["X-Shop-Domain"]) {
    baseHeaders["X-Shop-Domain"] = shopDomain;
  }

  try {
    const response = await fetchWithFreshTokenAndRetry({
      url,
      method,
      baseHeaders,
      body,
      customConfig,
      timeoutMs,
      allowAuthRetry,
    });

    // Handle 204 No Content
    if (response.status === 204) {
      return null;
    }

    const contentType = response.headers.get("content-type") || "";
    const rawText = await response.text();
    let data = rawText;
    if (contentType.includes("application/json") && rawText) {
      try {
        data = JSON.parse(rawText);
      } catch {
        data = rawText;
      }
    }

    if (!response.ok) {
      const rawDetail =
        typeof data === "object" && data !== null && (data.detail || data.message || data.error)
          ? data.detail || data.message || data.error
          : null;

      const textForCheck = String(rawDetail || (typeof data === "string" ? data : "")).toLowerCase();
      const isCloudflareOrProxyGatewayError =
        [502, 503, 504, 520, 521, 522, 524].includes(response.status) &&
        !rawDetail &&
        (textForCheck.includes("cloudflare") ||
          textForCheck.includes("origin web server") ||
          textForCheck.includes("<!doctype html") ||
          textForCheck.includes("<html") ||
          !textForCheck.trim());

      let fallbackMessage = `Unable to complete the request (HTTP ${response.status}). Please try again.`;
      if (response.status === 401 || response.status === 403) {
        fallbackMessage = "Store authentication expired or missing permissions. Please reload the app.";
      } else if (response.status === 404) {
        fallbackMessage = "The requested resource could not be found.";
      } else if (response.status === 429) {
        fallbackMessage = "Shopify rate limit reached. Please wait a moment and try again.";
      } else if (isCloudflareOrProxyGatewayError) {
        fallbackMessage =
          `The backend service could not be reached through the app proxy (HTTP ${response.status}). ` +
          "Verify the Python backend is running on port 8000 and refresh the status before retrying.";
      } else if (response.status >= 500) {
        fallbackMessage = "The server encountered an unexpected error. Please try again.";
      }

      const errorMessage = isCloudflareOrProxyGatewayError
        ? fallbackMessage
        : rawDetail || fallbackMessage;
      const err = new Error(typeof errorMessage === "string" ? errorMessage : JSON.stringify(errorMessage));
      err.status = response.status;
      err.isAuthError = response.status === 401;
      err.data = data;
      throw err;
    }

    return data;
  } catch (error) {
    if (error === "timeout" || error?.name === "AbortError") {
      if (externalSignal?.aborted) {
        const cancelErr = new Error("Request was cancelled.");
        cancelErr.name = "AbortError";
        cancelErr.isAbort = true;
        cancelErr.isCancelled = true;
        throw cancelErr;
      }
      const labelPrefix = requestLabel ? `${requestLabel} ` : "";
      const timeoutErr = new Error(
        `The ${labelPrefix}request timed out before receiving a response. Check the current status before retrying.`
      );
      timeoutErr.isTimeout = true;
      timeoutErr.status = 504;
      timeoutErr.cause = error;
      throw timeoutErr;
    }
    if (error?.name === "TypeError" && String(error?.message || "").toLowerCase().includes("fetch")) {
      const netErr = new Error("Unable to reach the backend service. Please check your connection and try again.");
      netErr.cause = error;
      console.error(`[ProductRank AI API] Network error on ${method} ${url}:`, error);
      throw netErr;
    }
    console.error(`[ProductRank AI API] Error on ${method} ${url}:`, error);
    throw error;
  }
}


/**
 * Retrieve an authenticated binary response, such as a generated image.
 */
export async function apiClientBlob(endpoint, options = {}) {
  const {
    method = "GET",
    headers = {},
    params,
    timeoutMs = 95000,
    ...customConfig
  } = options;

  const url = resolveApiUrl(endpoint, params);
  const externalSignal = customConfig.signal;

  const baseHeaders = {
    Accept: "image/*",
    ...headers,
  };

  const shopDomain = getShopDomain();
  if (shopDomain && !baseHeaders["X-Shop-Domain"]) {
    baseHeaders["X-Shop-Domain"] = shopDomain;
  }

  const response = await fetchWithFreshTokenAndRetry({
    url,
    method,
    baseHeaders,
    customConfig,
    timeoutMs,
  });

  if (!response.ok) {
    let detail = "";

    try {
      const data = await response.json();
      detail = data?.detail || data?.message || data?.error || "";
    } catch {
      // Use the fallback message below.
    }

    const err = new Error(
      detail || `Unable to retrieve generated image (HTTP ${response.status}).`
    );
    err.status = response.status;
    err.isAuthError = response.status === 401;
    if (externalSignal?.aborted) {
      err.isCancelled = true;
    }
    throw err;
  }

  return response.blob();
}
