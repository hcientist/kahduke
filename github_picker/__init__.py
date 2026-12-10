"""A repo, branch and folder picker for GitHub, as a reusable Django app.

Three layers, each optional:

- `client`: the GitHub calls (search repos, list branches, list a repo's
  folders with how many matching files each holds), cached with ETags.
- `urls`: JSON endpoints over the client, for any frontend.
- `forms` + `static/github_picker/picker.js`: a `<github-location-picker>`
  web component (combobox, branch list, folder browser) and a form field
  that renders it. It wraps plain inputs, so forms still work without JS.

The app knows nothing about who may use which repo. The project says so in
settings; see `conf.py` and README.md.
"""
