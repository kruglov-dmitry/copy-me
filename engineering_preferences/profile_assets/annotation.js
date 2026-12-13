document.addEventListener("input", (event) => {
  const search = event.target.closest("[data-category-search]");
  if (!search) return;
  const query = search.value.toLowerCase();
  for (const option of search.form.querySelectorAll("[data-category-option]")) {
    option.hidden = !option.firstElementChild.checked && !option.textContent.toLowerCase().includes(query);
  }
});
