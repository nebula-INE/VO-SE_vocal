# Maintainer scripts

- `setup/`: optional JUCE plugin directory setup helpers. Run from the
  repository root and review their effects before using `--move-files`.
- `legacy/`: archived helpers from an earlier Web render-endpoint experiment.
  They insert simulated placeholder audio into `server.js`; do not run them
  against the current application.
- Other scripts in this directory are maintained build, packaging, audit, and
  validation tools. Their callers are documented in their respective workflows
  or script headers.
