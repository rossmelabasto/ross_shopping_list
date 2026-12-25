// Everything works without this file. It only saves steps.

document.addEventListener("change", (event) => {
  if (event.target.matches("[data-submit]")) event.target.form.requestSubmit();
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const field = document.getElementById(button.dataset.copy);
  field.select();
  await navigator.clipboard.writeText(field.value);
  button.textContent = button.dataset.copied;
});

// The clipboard needs HTTPS or localhost.
if (navigator.clipboard) {
  for (const button of document.querySelectorAll("[data-copy]")) button.hidden = false;
}

document.addEventListener("htmx:afterRequest", (event) => {
  if (event.target.id !== "add" || !event.detail.successful) return;
  event.target.elements.text.value = "";
  event.target.elements.text.focus();
});

// New items go to the tab and person that are on screen.
document.addEventListener("htmx:configRequest", (event) => {
  if (event.target.id !== "add") return;
  const shown = new URLSearchParams(location.search);
  shown.delete("seq");
  if (shown.size) event.detail.path += `?${shown}`;
});

document.addEventListener("htmx:sendError", () => notify());
document.addEventListener("htmx:responseError", () => notify());

function notify() {
  const status = document.getElementById("status");
  const notice = document.createElement("div");
  notice.className = "notice error";
  notice.textContent = document.documentElement.lang === "es"
    ? "No se pudo guardar. Revisa tu conexión y vuelve a intentarlo."
    : "It was not saved. Check your connection and try again.";
  status.replaceChildren(notice);
}
