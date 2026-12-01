(() => {
  try {
    const saved = localStorage.getItem("job-radar:theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
      return;
    }
  } catch (_) {}
  document.documentElement.dataset.theme = "light";
})();
