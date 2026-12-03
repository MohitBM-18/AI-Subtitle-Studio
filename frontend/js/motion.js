/* ============================================================
   AI Subtitle Studio – Motion, Particles, Cursor Glow & Scroll
   ============================================================ */
(() => {
  // 1. Subtle Floating Particles (lightweight 2D canvas)
  const canvas = document.createElement("canvas");
  canvas.className = "ambient-particles";
  canvas.setAttribute("aria-hidden", "true");
  document.body.prepend(canvas);
  const ctx = canvas.getContext("2d");

  let w = (canvas.width = window.innerWidth);
  let h = (canvas.height = window.innerHeight);
  window.addEventListener(
    "resize",
    () => {
      w = canvas.width = window.innerWidth;
      h = canvas.height = window.innerHeight;
    },
    { passive: true }
  );

  const count = Math.min(36, Math.max(16, Math.floor(w / 48)));
  const particles = Array.from({ length: count }, () => ({
    x: Math.random() * w,
    y: Math.random() * h,
    r: Math.random() * 1.6 + 0.6,
    vx: (Math.random() - 0.5) * 0.22,
    vy: (Math.random() - 0.5) * 0.22 - 0.08,
    alpha: Math.random() * 0.35 + 0.12,
  }));

  // 2. Cursor-reactive ambient glow
  const glow = document.createElement("div");
  glow.className = "cursor-glow";
  glow.setAttribute("aria-hidden", "true");
  document.body.prepend(glow);

  let targetX = w * 0.5;
  let targetY = h * 0.25;
  let curX = targetX;
  let curY = targetY;

  window.addEventListener(
    "mousemove",
    (e) => {
      targetX = e.clientX;
      targetY = e.clientY;
    },
    { passive: true }
  );

  function frame() {
    curX += (targetX - curX) * 0.08;
    curY += (targetY - curY) * 0.08;
    glow.style.transform = `translate3d(${curX - 300}px, ${curY - 300}px, 0)`;

    if (ctx) {
      ctx.clearRect(0, 0, w, h);
      for (const p of particles) {
        p.x += p.vx;
        p.y += p.vy;
        if (p.x < -10) p.x = w + 10;
        if (p.x > w + 10) p.x = -10;
        if (p.y < -10) p.y = h + 10;
        if (p.y > h + 10) p.y = -10;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(255, 255, 255, ${p.alpha})`;
        ctx.fill();
      }
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  // 3. Scroll-triggered reveal with stagger support
  const revealEls = document.querySelectorAll(".reveal");
  revealEls.forEach((el, idx) => {
    if (el.closest(".reveal-stagger")) {
      el.style.transitionDelay = `${Math.min(idx % 6, 5) * 70}ms`;
    }
  });

  if ("IntersectionObserver" in window && revealEls.length) {
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-visible");
            io.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.08, rootMargin: "0px 0px -24px 0px" }
    );
    revealEls.forEach((el) => io.observe(el));
  } else {
    revealEls.forEach((el) => el.classList.add("is-visible"));
  }

  // 4. Sticky nav scroll blur & orb parallax
  const nav = document.querySelector(".nav");
  const orbs = document.querySelectorAll(".ambient-orb");
  window.addEventListener(
    "scroll",
    () => {
      const y = window.scrollY;
      if (nav) nav.classList.toggle("scrolled", y > 12);
      orbs.forEach((orb, idx) => {
        const speed = idx % 2 === 0 ? 0.12 : -0.09;
        orb.style.setProperty("--scroll-y", `${Math.round(y * speed)}px`);
      });
    },
    { passive: true }
  );

  // 5. Mobile navigation toggle
  const mobileToggle = document.getElementById("mobile-nav-toggle");
  const navLinks = document.getElementById("nav-links");
  if (mobileToggle && navLinks && !mobileToggle.dataset.navBound) {
    mobileToggle.dataset.navBound = "1";
    mobileToggle.addEventListener("click", () => {
      navLinks.classList.toggle("open");
    });
  }
})();
