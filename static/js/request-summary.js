/* Mostra no resumo o que ja foi respondido. Fica so nesta pagina: nada e salvo nem enviado. */
document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("form[data-request-review]");
  const list = document.querySelector("[data-summary-answers]");
  const empty = document.querySelector("[data-summary-empty]");
  if (!form || !list) return;
  const groups = [...form.querySelectorAll("[data-request-fields] :is(.request-field, .form-field)")]
    .filter((group) => !group.matches(".field-company, .field-sector"));
  const answer = (control) => {
    if (control.type === "file") return [...control.files].map((file) => file.name);
    if (["checkbox", "radio"].includes(control.type)) return control.checked ? [control.labels?.[0]?.textContent.trim() || "Sim"] : [];
    if (control.tagName === "SELECT") return [...control.selectedOptions].filter((option) => option.value).map((option) => option.textContent.trim());
    if (control.type === "date" && control.value) return [control.value.split("-").reverse().join("/")];
    if (control.type === "datetime-local" && control.value) return [new Date(control.value).toLocaleString("pt-BR", {dateStyle: "short", timeStyle: "short"})];
    return control.value.trim() ? [control.value.trim()] : [];
  };
  const update = () => {
    list.replaceChildren();
    groups.forEach((group) => {
      if (group.hidden) return;
      const controls = [...group.querySelectorAll("input:not([type=hidden]), select, textarea")];
      const values = controls.flatMap(answer);
      if (!values.length) return;
      const term = document.createElement("dt"), value = document.createElement("dd");
      term.textContent = (group.querySelector("legend, label")?.textContent || controls[0].name).trim().replace(/:$/, "");
      value.textContent = values.join(", ");
      list.append(term, value);
    });
    if (empty) empty.hidden = list.childElementCount > 0;
  };
  form.addEventListener("input", update);
  form.addEventListener("change", update);
  // O navegador pode repor os campos ao voltar para a pagina.
  window.addEventListener("pageshow", update);
  update();
});
