/* ============================================================================
   MOVIE MAGIC: Shared Frontend JavaScript Helpers
   ============================================================================ */

window.MovieMagic = {
  /**
   * Show a polished toast notification.
   */
  toast(message, type = "info", duration = 3800) {
    let container = document.getElementById("toast-container");
    if (!container) {
      container = document.createElement("div");
      container.id = "toast-container";
      container.className = "toast-container";
      document.body.appendChild(container);
    }
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateX(20px)";
      el.style.transition = "all 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, duration);
  },

  /**
   * Wrapper around fetch with JSON parsing & clear error extraction.
   */
  async api(url, options = {}) {
    const headers = {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    };
    const resp = await fetch(url, { ...options, headers });
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    if (!resp.ok) {
      const err = new Error(data.error || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  },

  /**
   * Escape HTML safely when rendering dynamic strings into templates.
   */
  esc(str) {
    const div = document.createElement("div");
    div.textContent = String(str ?? "");
    return div.innerHTML;
  },

  /**
   * Format currency in INR.
   */
  inr(amount) {
    return "₹" + Number(amount || 0).toLocaleString("en-IN");
  },

  /**
   * Format ISO timestamp cleanly.
   */
  formatDateTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("en-IN", {
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  },
};

document.addEventListener("DOMContentLoaded", () => {
  // Global City Selector sync
  const citySelect = document.getElementById("global-city-select");
  if (citySelect) {
    citySelect.addEventListener("change", async () => {
      const city = citySelect.value;
      try {
        await MovieMagic.api("/api/city", {
          method: "POST",
          body: JSON.stringify({ city }),
        });
        MovieMagic.toast(`Showing movies & theatres in ${city}`, "success", 2200);
        document.dispatchEvent(new CustomEvent("cityChanged", { detail: { city } }));
        // If on home or movies or movie detail, keep seamless UX
        if (window.location.pathname.startsWith("/movie/")) {
          if (typeof window.loadMovieShows === "function") {
            window.loadMovieShows();
          }
        }
      } catch (err) {
        MovieMagic.toast(err.message, "error");
      }
    });
  }

  // Global Navbar Search redirect
  const navSearchForm = document.getElementById("nav-search-form");
  if (navSearchForm) {
    navSearchForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = document.getElementById("nav-search-input");
      const q = (input?.value || "").trim();
      window.location.href = q ? `/movies?q=${encodeURIComponent(q)}` : "/movies";
    });
  }

  // Mobile Menu Drawer Toggle
  const mobileBtn = document.getElementById("mobile-menu-btn");
  const mobileDrawer = document.getElementById("mobile-drawer");
  if (mobileBtn && mobileDrawer) {
    mobileBtn.addEventListener("click", () => {
      mobileDrawer.style.display = mobileDrawer.style.display === "block" ? "none" : "block";
    });
  }

  // Copy Promo Code Chips
  document.querySelectorAll("[data-copy-promo]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const code = btn.getAttribute("data-copy-promo");
      navigator.clipboard?.writeText(code).catch(() => {});
      MovieMagic.toast(`Promo code ${code} copied! Apply it during checkout.`, "success", 2800);
    });
  });
});
