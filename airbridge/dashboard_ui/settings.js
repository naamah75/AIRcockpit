const form = document.querySelector("#key-form");
const key = document.querySelector("#key");
const save = document.querySelector("#save-key");
const state = document.querySelector("#key-state");
const feedback = document.querySelector("#key-feedback");

async function request(options) {
  const response = await fetch("/api/settings", options);
  const data = await response.json();
  if (!response.ok) throw new Error(translatedError(data.error) || tr("Richiesta non riuscita."));
  return data;
}

function showState(data) {
  state.textContent = data.configured ? tr("Chiave configurata") : tr("Chiave da configurare");
}

request()
  .then((data) => {
    showState(data);
    save.disabled = false;
  })
  .catch(() => { state.textContent = tr("Impostazioni non raggiungibili. Controlla l’accesso SSH a Ubuntu."); });

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  feedback.textContent = "";
  save.disabled = true;
  try {
    const data = await request({
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({key: key.value}),
    });
    key.value = "";
    showState(data);
    feedback.textContent = tr("Chiave salvata. Puoi usarla in Pianificazione.");
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    save.disabled = false;
  }
});
