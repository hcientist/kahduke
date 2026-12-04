// "Choose from Drive": Google's file picker. Picking files is what grants
// KahDuke (on the drive.file scope) access to them; the chosen ids are then
// posted to /drive/import/ like the Import buttons do.

(() => {
  const button = document.getElementById("drive-pick");
  const form = document.getElementById("drive-picked");
  const status = document.getElementById("drive-pick-status");
  if (!button) return;

  let pickerReady = null;
  const loadPicker = () => {
    pickerReady ??= new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://apis.google.com/js/api.js";
      script.onload = () => window.gapi.load("picker", { callback: resolve, onerror: reject });
      script.onerror = reject;
      document.head.append(script);
    });
    return pickerReady;
  };

  button.addEventListener("click", async () => {
    status.textContent = "Opening Google Drive…";
    try {
      const [response] = await Promise.all([
        fetch(button.dataset.tokenUrl, { credentials: "same-origin" }),
        loadPicker(),
      ]);
      const auth = await response.json();
      if (!response.ok) throw new Error(auth.error || "Couldn't reach Google Drive.");
      const { picker } = window.google;
      const markdown = new picker.DocsView(picker.ViewId.DOCS)
        .setMimeTypes("text/markdown,text/x-markdown,text/plain,application/vnd.google-apps.document")
        .setIncludeFolders(true)
        .setMode(picker.DocsViewMode.LIST);
      new picker.PickerBuilder()
        .setTitle("Choose kwizzes: Markdown files or Google Docs")
        .addView(markdown)
        .enableFeature(picker.Feature.MULTISELECT_ENABLED)
        .setOAuthToken(auth.token)
        .setDeveloperKey(auth.api_key)
        .setAppId(auth.app_id)
        .setOrigin(location.origin)
        .setCallback((data) => {
          if (data.action === picker.Action.CANCEL) status.textContent = "";
          if (data.action !== picker.Action.PICKED) return;
          for (const doc of data.docs) {
            const input = document.createElement("input");
            input.type = "hidden";
            input.name = "file_id";
            input.value = doc.id;
            form.append(input);
          }
          status.textContent = "Importing…";
          form.submit();
        })
        .build()
        .setVisible(true);
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message || "Couldn't open Google Drive.";
    }
  });
})();
