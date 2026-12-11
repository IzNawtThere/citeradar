document.addEventListener("DOMContentLoaded", () => {
  // Copy-to-clipboard buttons inside code windows
  document.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const targetId = btn.getAttribute("data-copy-target");
      const el = targetId ? document.getElementById(targetId) : null;
      if (!el) return;
      const text = el.textContent || "";
      try {
        await navigator.clipboard.writeText(text);
        const orig = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = orig;
        }, 1600);
      } catch {
        btn.textContent = "Select & Copy";
      }
    });
  });

  // Auditor preset URL chips
  const urlInput = document.getElementById("audit-url-input");
  document.querySelectorAll("[data-preset-url]").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (!urlInput) return;
      urlInput.value = chip.getAttribute("data-preset-url") || "";
      urlInput.focus();
    });
  });

  // Loading state on form submission so crawls / AI checks feel responsive
  document.querySelectorAll("form[data-loading-label]").forEach((form) => {
    form.addEventListener("submit", () => {
      const submitBtn = form.querySelector("button[type='submit']");
      if (submitBtn) {
        submitBtn.setAttribute("data-original-text", submitBtn.textContent || "");
        submitBtn.textContent = form.getAttribute("data-loading-label") || "Working...";
        submitBtn.disabled = true;
      }
    });
  });
});
