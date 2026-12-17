export async function api(path, {method = 'GET', body, signal} = {}) {
  const options = {method, signal, headers: {Accept: 'application/json'}};
  if (body instanceof FormData) options.body = body;
  else if (body != null) { options.body = JSON.stringify(body); options.headers['Content-Type'] = 'application/json'; }
  const response = await fetch('/api/v1' + path, options);
  let value; try { value = await response.json(); } catch { value = null; }
  if (!response.ok) {
    const detail = value?.detail || value?.error;
    const message = typeof detail === 'string' ? detail : detail?.message || detail?.code || (Array.isArray(detail) ? detail.map(item => item.msg).join('；') : null);
    const error = new Error(message || '请求失败（' + response.status + '）'); error.status = response.status; error.detail = detail; throw error;
  }
  return value || {};
}
export const readerAPI = (path, options) => api('/reader' + path, options);
