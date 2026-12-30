const pairs = JSON.parse(document.getElementById("sector-pairs").textContent);
const company = document.getElementById("id_company");
const sector = document.getElementById("id_sector");
company.addEventListener("change", () => {
  sector.replaceChildren(new Option("Todos", ""));
  for (const [id, label] of pairs[company.value] || []) sector.add(new Option(label, id));
  sector.disabled = !company.value;
});
