(() => {
  const panel = document.getElementById("mailroom-inbox");
  const url = new URL(location.href);
  url.searchParams.set("fragment", "1");
  let pending = false;
  async function refresh() {
    if (pending || document.hidden || !panel.isConnected) return;
    pending = true;
    try {
      const response = await fetch(url, {cache: "no-store", redirect: "error"});
      if (response.status === 403) {
        panel.textContent = "Sign in again to see your inbox.";
      } else if (response.ok) {
        const html = await response.text();
        if (!panel.contains(document.activeElement) && !window.getSelection().toString()) panel.innerHTML = html;
      }
    } catch {
      // Keep the last rendered page while offline.
    } finally {
      pending = false;
    }
  }
  setInterval(refresh, 20000);
  document.addEventListener("visibilitychange", refresh);
})();
