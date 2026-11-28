/* Set apiBase to the public HTTPS API Gateway URL, including the /api suffix. */
(() => {
  "use strict";
  const isLocal = /^(localhost|127\\.0\\.0\\.1)$/.test(location.hostname);
  window.APPAM_CONFIG = Object.assign(
    { apiBase: isLocal ? "http://localhost:8080/api" : "" },
    window.APPAM_CONFIG || {}
  );
})();