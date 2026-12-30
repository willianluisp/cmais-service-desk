/* Arrastar cartões no quadro. O servidor decide se o movimento vale e quais dados pede;
 * o cartão só muda de coluna depois de confirmar. */
document.addEventListener("DOMContentLoaded", () => {
  const board = document.querySelector("[data-board]");
  const dialog = document.querySelector("#move-dialog");
  if (!board || !dialog) return;
  const content = dialog.querySelector("[data-move-content]");
  const columns = [...board.querySelectorAll("[data-column]")];
  board.addEventListener("click", async (event) => {
    const toggle = event.target.closest(".column-toggle");
    if (toggle) {
      const expanded = toggle.getAttribute("aria-expanded") !== "true";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.setAttribute("aria-label", (expanded ? "Recolher " : "Expandir ") + toggle.dataset.label);
      document.getElementById(toggle.getAttribute("aria-controls")).hidden = !expanded;
      return;
    }
    const more = event.target.closest("[data-more]");
    if (!more || more.disabled) return;
    const row = more.closest("[data-more-row]");
    const url = new URL(location.href);
    url.searchParams.set("column", more.closest("[data-column]").dataset.column);
    url.searchParams.set("cursor", more.dataset.more);
    more.disabled = true;
    try {
      const response = await fetch(url, {credentials: "same-origin"});
      if (!response.ok || response.redirected) throw new Error();
      const fragment = document.createElement("template");
      fragment.innerHTML = await response.text();
      const first = fragment.content.querySelector(".board-card");
      row.replaceWith(fragment.content);
      first?.focus({preventScroll: true});
    } catch {
      more.disabled = false;
      row.querySelector("[role=status]").textContent = "Não foi possível carregar. Tente novamente.";
    }
  });
  let card = null;
  let request = 0;

  const clear = () => columns.forEach((column) => column.classList.remove("is-target", "is-over"));
  const fail = (text) => {
    const message = document.createElement("p");
    message.id = "move-title";
    message.textContent = text;
    const close = document.createElement("button");
    close.type = "button";
    close.className = "button button-secondary";
    close.dataset.moveCancel = "";
    close.textContent = "Fechar";
    content.replaceChildren(message, close);
  };

  board.addEventListener("dragstart", (event) => {
    card = event.target.closest?.("[data-move-url]");
    if (!card) return;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", card.href);
    card.classList.add("is-dragging");
    const origin = card.closest("[data-column]");
    columns.forEach((column) => column.classList.toggle("is-target", column !== origin));
  });
  board.addEventListener("dragend", () => {
    card?.classList.remove("is-dragging");
    card = null;
    clear();
  });
  columns.forEach((column) => {
    const accepts = () => card && card.closest("[data-column]") !== column;
    column.addEventListener("dragover", (event) => {
      if (!accepts()) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      column.classList.add("is-over");
    });
    column.addEventListener("dragleave", (event) => {
      if (!column.contains(event.relatedTarget)) column.classList.remove("is-over");
    });
    column.addEventListener("drop", async (event) => {
      if (!accepts()) return;
      event.preventDefault();
      const url = card.dataset.moveUrl + column.dataset.column + "/";
      const current = ++request;
      try {
        const response = await fetch(url, {credentials: "same-origin"});
        // Sessão encerrada redireciona para o login: não é um formulário de movimento.
        if (!response.ok || response.redirected) throw new Error("move");
        const html = await response.text();
        if (current !== request) return;
        content.innerHTML = html;
        const filters = content.querySelector('[name="board_filters"]');
        if (filters) filters.value = location.search.slice(1);
      } catch {
        if (current !== request) return;
        fail("Não foi possível mover agora. Atualize a página e tente de novo.");
      }
      if (!dialog.open) dialog.showModal();
      content.querySelector("select, textarea, input:not([type=hidden]), button")?.focus();
    });
  });
  dialog.addEventListener("click", (event) => {
    if (event.target.closest("[data-move-cancel]")) dialog.close();
  });
  dialog.addEventListener("submit", (event) => {
    const button = event.target.querySelector("button[type=submit]");
    if (button.disabled) event.preventDefault();
    button.disabled = true;
    button.textContent = "Salvando…";
  });
});
