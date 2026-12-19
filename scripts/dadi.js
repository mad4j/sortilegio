(() => {
  const panel = document.createElement("details");
  Object.assign(panel.style, {
    position: "fixed",
    insetInlineEnd: "1rem",
    bottom: "1rem",
    zIndex: "10",
    padding: ".5rem",
    background: "var(--bg)",
    color: "var(--fg)",
    border: "1px solid currentColor",
    borderRadius: ".4rem",
  });
  panel.innerHTML = `
    <summary>Dadi</summary>
    <button type="button" data-dadi="1">Lancia 1d6</button>
    <button type="button" data-dadi="2">Lancia 2d6</button>
    <div role="status">Nessun lancio.</div>
  `;
  const result = panel.querySelector("[role=status]");
  for (const button of panel.querySelectorAll("[data-dadi]")) {
    button.addEventListener("click", () => {
      const rolls = Array.from({ length: Number(button.dataset.dadi) },
        () => 1 + Math.floor(Math.random() * 6));
      const total = rolls.reduce((sum, roll) => sum + roll, 0);
      result.textContent = rolls.length === 1
        ? `Risultato: ${total}`
        : `Risultato: ${rolls.join(" + ")} = ${total}`;
    });
  }
  document.body.append(panel);
})();
