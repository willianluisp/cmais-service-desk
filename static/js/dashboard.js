/* Abre os chamados de cada numero na propria tela. Sem JavaScript, o link leva para a lista filtrada. */
document.addEventListener("DOMContentLoaded", () => {
  const panel = document.querySelector("#stat-tickets");
  const list = document.querySelector("#stat-tickets-list");
  const title = document.querySelector("#stat-tickets-title");
  const buttons = [...document.querySelectorAll("[data-stat-toggle]")];
  if (!panel || !list || !title) return;
  const mark = (current) => buttons.forEach((button) => button.setAttribute("aria-expanded", String(button === current)));
  const close = () => {
    const current = buttons.find((button) => button.getAttribute("aria-expanded") === "true");
    panel.hidden = true; list.replaceChildren(); mark(null); current?.focus();
  };
  document.addEventListener("htmx:beforeRequest", (event) => {
    const button = event.detail.elt;
    if (!buttons.includes(button)) return;
    if (button.getAttribute("aria-expanded") === "true") { event.preventDefault(); close(); }
  });
  document.addEventListener("htmx:afterSwap", (event) => {
    const button = event.detail.requestConfig?.elt;
    if (event.detail.target !== list || !buttons.includes(button)) return;
    // Sessao expirada ou resposta inesperada: segue para a pagina normal.
    if (!list.querySelector(".ticket-table")) { window.location.assign(button.href); return; }
    const total = Number(button.querySelector("b").textContent);
    title.textContent = `${button.querySelector("small").textContent} · ${total} ${total === 1 ? "chamado" : "chamados"}`;
    panel.querySelector("[data-stat-link]").href = button.href;
    panel.hidden = false; mark(button);
    title.focus({preventScroll: true});
    panel.scrollIntoView({block: "nearest"});
  });
  ["htmx:responseError", "htmx:sendError"].forEach((name) => document.addEventListener(name, (event) => {
    if (buttons.includes(event.detail.elt)) window.location.assign(event.detail.elt.href);
  }));
  panel.querySelector("[data-stat-close]").addEventListener("click", close);
});
