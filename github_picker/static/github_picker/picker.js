// <github-location-picker>: helps fill in a GitHub repo, branch and folder.
//
// It enhances inputs that are already in the page, so a form keeps working
// without JS (or if GitHub is down):
//
//   <github-location-picker endpoint="/github-picker/">
//     <input name="repo" data-github-part="repo">
//     <input name="branch" data-github-part="branch">
//     <input name="path" data-github-part="path">
//     <input type="checkbox" name="can_write" data-github-part="write">  (optional)
//   </github-location-picker>
//
// The repo input becomes a combobox (your repos first, then GitHub search),
// the branch input gets the repo's branches, and the folder input gets a
// "Browse" button that walks the repo's folders, with how many matching
// files each holds. Pasting a GitHub link fills in all three.
//
// The endpoint is the prefix of the app's JSON views (repos/, branches/,
// tree/), or the repos/ view's URL, so a page built with a frontend framework can use the same element,
// or call those views and draw its own UI.
//
// Fires "github-location-change" with detail {repo, branch, path, info} when
// the choice changes; `info` is what GitHub said about the repo, if known.
// Style it with the CSS custom properties in picker.css.

(() => {
  if (customElements.get("github-location-picker")) return;

  const GITHUB_URL = /^(?:https?:\/\/)?github\.com\/([^/\s]+\/[^/\s]+?)(?:\.git)?(?:\/tree\/([^/\s]+)(?:\/(\S*))?)?\/?$/;
  const REPO_NAME = /^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/;
  let uid = 0;

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === false || value == null) continue;
      if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else el.setAttribute(key, value === true ? "" : value);
    }
    el.append(...children.flat().filter((c) => c != null && c !== false));
    return el;
  }

  class GitHubLocationPicker extends HTMLElement {
    connectedCallback() {
      if (this.ready) return;
      this.ready = true;
      this.id ||= `ghp-${++uid}`;
      // The prefix of the JSON views; the repos/ view's own URL works too.
      this.endpoint = (this.getAttribute("endpoint") || "/github-picker/")
        .replace(/\/?$/, "/").replace(/repos\/$/, "");
      this.repoInput = this.querySelector("[data-github-part=repo]");
      this.branchInput = this.querySelector("[data-github-part=branch]");
      this.pathInput = this.querySelector("[data-github-part=path]");
      this.writeInput = this.querySelector("[data-github-part=write]");
      if (!this.repoInput) return;
      this.info = null;
      this.tree = null;
      this.loadedRepo = "";
      this.status = h("p", { class: "ghp-status", role: "status", "aria-live": "polite" });
      this.append(this.status);
      this.setUpRepo();
      if (this.branchInput) this.setUpBranch();
      if (this.pathInput) this.setUpPath();
      if (REPO_NAME.test(this.repoInput.value.trim())) this.loadRepo();
    }

    // --- talking to the server --------------------------------------------

    async get(view, params, signal) {
      const url = `${this.endpoint}${view}/?${new URLSearchParams(params)}`;
      const response = await fetch(url, { credentials: "same-origin", signal, headers: { Accept: "application/json" } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `The server answered ${response.status}.`);
      return data;
    }

    say(text, kind = "") {
      this.status.textContent = text;
      this.status.dataset.kind = kind;
    }

    changed() {
      this.dispatchEvent(new CustomEvent("github-location-change", {
        bubbles: true,
        detail: {
          repo: this.repoInput.value.trim(),
          branch: this.branchInput?.value.trim() ?? "",
          path: this.pathInput?.value.trim() ?? "",
          info: this.info,
        },
      }));
    }

    // --- repo: a combobox ---------------------------------------------------

    setUpRepo() {
      const input = this.repoInput;
      this.listbox = h("ul", { class: "ghp-listbox", role: "listbox", id: `${this.id}-repos`, hidden: true });
      input.after(this.listbox);
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-autocomplete", "list");
      input.setAttribute("aria-expanded", "false");
      input.setAttribute("aria-controls", this.listbox.id);
      input.autocomplete = "off";
      this.options = [];
      this.active = -1;

      let timer = null;
      input.addEventListener("input", () => {
        if (this.fillFromUrl(input.value)) return;
        clearTimeout(timer);
        timer = setTimeout(() => this.search(input.value), 250);
      });
      input.addEventListener("focus", () => {
        if (!input.value.trim()) this.search("");
      });
      input.addEventListener("keydown", (e) => this.repoKey(e));
      input.addEventListener("blur", () => {
        // Let a click on an option land first.
        setTimeout(() => {
          this.close();
          this.commitRepo();
        }, 150);
      });
    }

    fillFromUrl(text) {
      const match = text.trim().match(GITHUB_URL);
      if (!match) return false;
      this.repoInput.value = match[1];
      if (this.branchInput && match[2]) this.branchInput.value = match[2];
      if (this.pathInput && match[3]) this.pathInput.value = match[3].replace(/\/$/, "");
      this.close();
      this.commitRepo();
      return true;
    }

    async search(text) {
      this.searchAbort?.abort();
      this.searchAbort = new AbortController();
      try {
        const data = await this.get("repos", { q: text.trim() }, this.searchAbort.signal);
        this.showOptions(data.repos);
      } catch (error) {
        if (error.name !== "AbortError") this.say(error.message, "error");
      }
    }

    showOptions(repos) {
      this.options = repos;
      this.active = -1;
      this.repoInput.removeAttribute("aria-activedescendant");
      this.listbox.replaceChildren(...repos.map((repo, i) => h("li", {
        role: "option",
        id: `${this.id}-repo-${i}`,
        "aria-selected": "false",
        onmousedown: (e) => e.preventDefault(),
        onclick: () => this.pick(i),
      },
      h("span", { class: "ghp-name" }, repo.full_name),
      repo.private ? h("span", { class: "ghp-tag" }, "private") : null,
      repo.can_write ? h("span", { class: "ghp-tag" }, "can commit") : null,
      repo.yours ? null : h("span", { class: "ghp-tag quiet" }, "public, read-only"),
      repo.description ? h("span", { class: "ghp-desc" }, repo.description) : null)));
      const open = repos.length > 0 && document.activeElement === this.repoInput;
      this.listbox.hidden = !open;
      this.repoInput.setAttribute("aria-expanded", String(open));
      if (!repos.length && this.repoInput.value.trim().length >= 2) this.say("No matching repos.");
      else if (this.status.dataset.kind !== "error") this.say("");
    }

    close() {
      this.listbox.hidden = true;
      this.repoInput.setAttribute("aria-expanded", "false");
      this.repoInput.removeAttribute("aria-activedescendant");
    }

    repoKey(e) {
      const open = !this.listbox.hidden;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!open) { this.search(this.repoInput.value); return; }
        const step = e.key === "ArrowDown" ? 1 : -1;
        this.highlight((this.active + step + this.options.length) % this.options.length);
      } else if (e.key === "Enter" && open && this.active >= 0) {
        e.preventDefault();
        this.pick(this.active);
      } else if (e.key === "Escape" && open) {
        e.preventDefault();
        this.close();
      }
    }

    highlight(index) {
      const items = this.listbox.children;
      items[this.active]?.setAttribute("aria-selected", "false");
      this.active = index;
      const item = items[index];
      item.setAttribute("aria-selected", "true");
      item.scrollIntoView({ block: "nearest" });
      this.repoInput.setAttribute("aria-activedescendant", item.id);
    }

    pick(index) {
      this.repoInput.value = this.options[index].full_name;
      this.close();
      this.commitRepo();
    }

    // The repo box holds a repo name: load its branches and folders.
    commitRepo() {
      const name = this.repoInput.value.trim();
      if (name === this.loadedRepo) return;
      if (!REPO_NAME.test(name)) {
        if (name) this.say("Use owner/name, or paste a GitHub link.", "error");
        return;
      }
      this.loadRepo();
    }

    async loadRepo() {
      const name = this.repoInput.value.trim();
      this.loadedRepo = name;
      this.tree = null;
      this.info = null;
      this.say(`Looking up ${name}…`);
      try {
        const data = await this.get("branches", { repo: name });
        if (this.repoInput.value.trim() !== name) return;
        this.info = data.repo;
        this.fillBranches(data);
        this.applyWrite();
        this.say(`${data.repo.full_name}: ${data.branches.length} branch${data.branches.length === 1 ? "" : "es"}${data.repo.private ? ", private" : ""}.`);
        this.changed();
        this.loadTree();
      } catch (error) {
        if (this.repoInput.value.trim() === name) this.say(error.message, "error");
      }
    }

    // A repo the project didn't offer (a public one found by search) can't
    // be committed to; an offered one says whether it can.
    applyWrite() {
      const box = this.writeInput;
      if (!box || !this.info) return;
      const writable = this.info.yours && this.info.can_write !== false;
      box.disabled = !writable;
      if (!writable) box.checked = false;
    }

    // --- branch: suggestions from the repo ----------------------------------

    setUpBranch() {
      this.branchList = h("datalist", { id: `${this.id}-branches` });
      this.branchInput.after(this.branchList);
      this.branchInput.setAttribute("list", this.branchList.id);
      this.branchInput.addEventListener("change", () => {
        this.tree = null;
        this.changed();
        this.loadTree();
      });
    }

    fillBranches(data) {
      if (!this.branchInput) return;
      this.branchList.replaceChildren(...data.branches.map((name) => h("option", { value: name },
        name === data.default ? "default branch" : null)));
      this.branchInput.placeholder = data.default ? `${data.default} (the default)` : "the default branch";
    }

    // --- folder: a browser over the repo's tree ---------------------------

    setUpPath() {
      this.folderList = h("datalist", { id: `${this.id}-folders` });
      this.pathInput.after(this.folderList);
      this.pathInput.setAttribute("list", this.folderList.id);
      this.pathInput.addEventListener("change", () => this.changed());
      this.browseButton = h("button", {
        type: "button",
        class: "ghp-browse",
        "aria-expanded": "false",
        "aria-controls": `${this.id}-browser`,
        onclick: () => this.toggleBrowser(),
      }, "Browse folders");
      this.browser = h("div", { class: "ghp-browser", id: `${this.id}-browser`, hidden: true });
      this.folderList.after(this.browseButton, this.browser);
    }

    async loadTree() {
      if (!this.pathInput) return null;
      const repo = this.loadedRepo;
      const branch = this.branchInput?.value.trim() ?? "";
      const key = `${repo}@${branch}`;
      if (this.tree?.key === key) return this.tree;
      if (this.treeLoading?.key === key) return this.treeLoading.promise;
      const promise = this.get("tree", { repo, branch }).then((data) => {
        this.tree = { key, ...data };
        this.folderList.replaceChildren(...data.folders.filter((f) => f.path).map((f) =>
          h("option", { value: f.path }, `${f.count} file${f.count === 1 ? "" : "s"}`)));
        return this.tree;
      });
      this.treeLoading = { key, promise };
      try {
        return await promise;
      } catch (error) {
        this.say(error.message, "error");
        return null;
      } finally {
        if (this.treeLoading?.key === key) this.treeLoading = null;
      }
    }

    async toggleBrowser() {
      const open = this.browser.hidden;
      this.browseButton.setAttribute("aria-expanded", String(open));
      if (!open) { this.browser.hidden = true; return; }
      if (!REPO_NAME.test(this.repoInput.value.trim())) {
        this.say("Choose a repo first.", "error");
        this.browseButton.setAttribute("aria-expanded", "false");
        return;
      }
      if (this.loadedRepo !== this.repoInput.value.trim()) await this.loadRepo();
      this.browser.hidden = false;
      this.browser.replaceChildren(h("p", { class: "ghp-note" }, "Loading folders…"));
      const tree = await this.loadTree();
      if (tree) this.showFolder(this.pathInput.value.trim().replace(/^\/|\/$/g, ""));
      else this.browser.hidden = true;
    }

    showFolder(path) {
      const tree = this.tree;
      const byPath = new Map(tree.folders.map((f) => [f.path, f.count]));
      if (!byPath.has(path)) path = "";
      const prefix = path ? `${path}/` : "";
      const children = tree.folders.filter((f) => f.path.startsWith(prefix) && f.path !== path
        && !f.path.slice(prefix.length).includes("/"));
      const files = tree.files.filter((f) => f.startsWith(prefix) && !f.slice(prefix.length).includes("/"));
      const repoName = this.loadedRepo.split("/")[1];
      const crumbs = [h("button", { type: "button", class: "ghp-crumb", onclick: () => this.showFolder("") }, repoName)];
      let so = "";
      for (const part of path ? path.split("/") : []) {
        so = so ? `${so}/${part}` : part;
        const target = so;
        crumbs.push(" / ", h("button", { type: "button", class: "ghp-crumb", onclick: () => this.showFolder(target) }, part));
      }
      const count = byPath.get(path) ?? 0;
      const folderButton = (f) => h("li", {},
        h("button", { type: "button", class: "ghp-folder", onclick: () => this.showFolder(f.path) },
          h("span", {}, `${f.path.slice(prefix.length)}/`),
          h("span", { class: "ghp-count" }, f.count ? `${f.count} file${f.count === 1 ? "" : "s"}` : "none")));
      // Folders with matching files first; the rest tucked away.
      const full = children.filter((f) => f.count);
      const empty = children.filter((f) => !f.count);
      const heading = h("p", { class: "ghp-here" }, `${count} matching file${count === 1 ? "" : "s"} in here${children.length ? ", counting subfolders" : ""}.`);
      const parts = [
        h("nav", { class: "ghp-crumbs", "aria-label": "Folder path" }, crumbs),
        heading,
        full.length ? h("ul", { class: "ghp-folders" }, full.map(folderButton)) : null,
        empty.length ? h("details", { class: "ghp-empty" },
          h("summary", {}, `${empty.length} folder${empty.length === 1 ? "" : "s"} without matching files`),
          h("ul", { class: "ghp-folders" }, empty.map(folderButton))) : null,
        files.length ? h("details", { class: "ghp-files" },
          h("summary", {}, `${files.length} file${files.length === 1 ? "" : "s"} directly in here`),
          h("ul", {}, files.slice(0, 50).map((f) => h("li", {}, f.slice(prefix.length))))) : null,
        tree.truncated ? h("p", { class: "ghp-note" }, "This repo is too big for GitHub to list in full, so some folders may be missing.") : null,
        h("p", { class: "ghp-actions" },
          h("button", { type: "button", class: "ghp-choose", onclick: () => this.chooseFolder(path) },
            path ? `Use ${path}/` : "Use the whole repo"),
          h("button", { type: "button", class: "ghp-cancel", onclick: () => this.toggleBrowser() }, "Close")),
      ];
      this.browser.replaceChildren(...parts.filter(Boolean));
      this.browser.querySelector(":scope > .ghp-folders .ghp-folder, .ghp-choose").focus();
    }

    chooseFolder(path) {
      this.pathInput.value = path;
      this.browser.hidden = true;
      this.browseButton.setAttribute("aria-expanded", "false");
      this.pathInput.focus();
      this.say(path ? `Folder: ${path}/` : "The whole repo.");
      this.changed();
    }
  }

  customElements.define("github-location-picker", GitHubLocationPicker);
})();
