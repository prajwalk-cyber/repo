// AnonChat / AfterClass Dynamic Host Configuration
(function() {
  var backendUrl = "https://api.afterclass.bond";
  if (typeof window !== "undefined" && window.location) {
    var loc = window.location;
    var host = loc.hostname;
    // Local development or private LAN testing
    if (host === "localhost" || host === "127.0.0.1" || host.startsWith("192.168.") || host.startsWith("10.") || host.startsWith("172.")) {
      var port = loc.port ? (loc.port === "3000" ? "8000" : loc.port) : "8000";
      backendUrl = loc.protocol + "//" + host + ":" + port;
    } else if (host === "api.afterclass.bond") {
      backendUrl = loc.origin;
    }
  }
  window.ANONCHAT_BACKEND_URL = backendUrl;
})();
