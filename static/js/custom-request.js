document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-required-choice]").forEach((group) => {
    const boxes = [...group.querySelectorAll('input[type="checkbox"]')];
    if (!boxes.length) return;
    const validate = () => boxes[0].setCustomValidity(boxes.some((box) => box.checked) ? "" : "Selecione pelo menos uma opção.");
    boxes.forEach((box) => box.addEventListener("change", validate));
    validate();
  });
});

document.querySelectorAll("[data-departure-type]").forEach((kind) => {
  const date = kind.closest(".custom-request").querySelector("[data-departure-date]");
  const group = date?.closest(".request-field");
  if (!group) return;
  const update = () => {
    group.hidden = date.disabled = kind.value === "Desligamento imediato";
  };
  update();
  kind.addEventListener("change", update);
});

document.querySelectorAll("[data-no-impact]").forEach((kind) => {
  const impact = kind.closest(".custom-request")?.querySelector('[name="impact"]');
  const group = impact?.closest(".request-field");
  if (!group) return;
  const update = () => {
    const planned = kind.value === kind.dataset.noImpact;
    group.hidden = impact.disabled = planned;
    impact.required = !planned;
    group.toggleAttribute('data-optional', planned);
  };
  update();
  kind.addEventListener("change", update);
  window.addEventListener("pageshow", update);
});
