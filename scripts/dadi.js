(() => {
  const PIPS = {
    1: [[50, 50]],
    2: [[28, 28], [72, 72]],
    3: [[28, 28], [50, 50], [72, 72]],
    4: [[28, 28], [72, 28], [28, 72], [72, 72]],
    5: [[28, 28], [72, 28], [50, 50], [28, 72], [72, 72]],
    6: [[28, 28], [72, 28], [28, 50], [72, 50], [28, 72], [72, 72]],
  };
  const dieSvg = (value) => `
    <svg viewBox="0 0 100 100" width="64" height="64" role="img" aria-label="Dado: ${value}">
      <rect x="4" y="4" width="92" height="92" rx="16" fill="#fff" stroke="#222" stroke-width="4"/>
      ${PIPS[value].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="9" fill="#222"/>`).join("")}
    </svg>`;
  const roll = () => 1 + Math.floor(Math.random() * 6);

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
    <button type="button" data-dice title="Rilancia i dadi" aria-label="Rilancia i dadi"
      style="display:flex;gap:.5rem;padding:.25rem;margin-top:.5rem;background:none;border:0;cursor:pointer"></button>
  `;
  const dice = panel.querySelector("[data-dice]");
  const rollDice = () => {
    dice.innerHTML = [roll(), roll()].map(dieSvg).join("");
  };
  dice.addEventListener("click", rollDice);
  panel.addEventListener("toggle", () => {
    if (panel.open) rollDice();
  });
  document.body.append(panel);
})();