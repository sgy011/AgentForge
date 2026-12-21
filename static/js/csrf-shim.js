/* CSRF shim：自动为写操作 fetch 附带 X-CSRF-Token（双 Cookie 提交）。
 *
 * 服务端 CsrfMiddleware 会给每个会话下发可读的 csrf_token Cookie，
 * 并对「带登录会话的 /api/* 写操作」校验请求头 X-CSRF-Token 是否与 Cookie 一致。
 * 这里统一拦截 window.fetch，业务代码无需改动；XMLHttpRequest 在本项目未使用。
 *
 * 必须早于业务脚本加载（放在页面 <head> 或 <script> 最前）。
 */
(function () {
  if (window.__csrfShimInstalled) return;
  window.__csrfShimInstalled = true;

  var WRITE = { POST: 1, PUT: 1, PATCH: 1, DELETE: 1 };

  function readToken() {
    var m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  var token = readToken();
  try {
    var bc = new BroadcastChannel('toolstack-csrf');
    bc.onmessage = function (e) { if (e && e.data && e.data.token) token = e.data.token; };
  } catch (_) {}

  var raw = window.fetch.bind(window);
  window.fetch = function (input, init) {
    try {
      var opts = init || {};
      if (typeof input === 'object' && input !== null && !init && typeof Request !== 'undefined' && input instanceof Request) {
        // Request 实例：直接透传（Request 自带 headers，无法可靠改写）
        return raw(input);
      }
      var method = String(
        (opts.method) ||
        (typeof input === 'object' && input !== null && input.method) ||
        'GET'
      ).toUpperCase();
      if (WRITE[method] && token) {
        var headers = new Headers((opts.headers) || (typeof input === 'object' && input !== null && input.headers) || undefined);
        if (!headers.has('X-CSRF-Token')) headers.set('X-CSRF-Token', token);
        opts = Object.assign({}, opts, {
          headers: headers,
          credentials: opts.credentials || 'same-origin'
        });
      }
    } catch (e) {
      // 任何异常都退回原始 fetch，绝不因 shim 失败阻断业务
      return raw(input, init);
    }
    return raw(input, opts);
  };

  // 每 10 分钟刷新一次令牌缓存防止过期漂移
  setInterval(function () {
    var t = readToken();
    if (t) token = t;
  }, 600000);
})();
