(() => {
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    });
  }

  // Fallback mobile nav toggle for pages that don't load motion.js
  const bindMobileNav = () => {
    const mobileToggle = document.getElementById("mobile-nav-toggle");
    const navLinks = document.getElementById("nav-links");
    if (mobileToggle && navLinks && !mobileToggle.dataset.navBound) {
      mobileToggle.dataset.navBound = "1";
      mobileToggle.addEventListener("click", () => {
        navLinks.classList.toggle("open");
      });
    }
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindMobileNav);
  } else {
    bindMobileNav();
  }

  let deferredPrompt = null;
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredPrompt = e;

    const navLinks = document.getElementById("nav-links");
    if (!navLinks || document.getElementById("pwa-install-btn")) return;

    const btn = document.createElement("button");
    btn.id = "pwa-install-btn";
    btn.type = "button";
    btn.className = "nav-link pwa-install-btn";
    btn.textContent = "Install App";
    btn.addEventListener("click", async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      await deferredPrompt.userChoice;
      deferredPrompt = null;
      btn.remove();
    });
    navLinks.appendChild(btn);
  });
})();
