@AGENTS.md

## Claude Code only

- A Shiv session is a Claude Code session whose working folder is this checkout: the startup brief
  hook, permissions and the sandbox load only from there. Folders added to a session (`--add-dir`,
  other workspace folders) give file access; their hooks, permissions and sandbox do not load, so
  work in them stays under Shiv's own rules.
- The VS Code extension runs every chat in the window's first workspace folder (checked in extension
  2.1.341). For Shiv in the chat panel, open a workspace whose first folder is this checkout
  (template: docs/SETUP.md, "Talking to Shiv"); in a terminal, start `claude` from the checkout.
  `/status` shows the setting sources.
- Models: no role definition sets one; `/model` switches the session's model and its subagents
  follow it by default. Headless engine runs use `engines.<name>.model` in `$SHIV_HOME/config.json`
  (default `claude-opus-5-5`); another model gets its own named engine, picked per run with
  `python3 -m shiv.evals trial-run --trial T --engine NAME`.
