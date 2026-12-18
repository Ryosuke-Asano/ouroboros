# Devin ACP execution

Install Devin CLI on the machine running Ouroboros. Run `devin auth login` as
the same OS user, then check `devin auth status`. Confirm that `devin acp --help`
lists the in-process option. Use PATH, `OUROBOROS_DEVIN_CLI_PATH` or
`orchestrator.devin_cli_path` to select the executable.

In Console, choose Devin for the Execute stage and leave the model at its
agent default. Keep an independently authenticated LLM backend for interview,
evaluation and reflection. Equivalent stage override in config.yaml:

```yaml
orchestrator:
  runtime_profile:
    stages:
      execute: devin
```

Each task starts a fresh local stdio process in the worker directory.
There is no session resume, automatic retry, shared MCP forwarding or
interactive approval. System instructions are included in the prompt.
The default acceptEdits maps to accept-edits. The default permission mode
named default maps to ask. Plan and ask require native support.
Additional permission requests are declined, so some commands may be blocked.

Only use trusted workspaces in an isolated single-user environment.
The standard full code tool set uses Devin's native tools. ACP does not enforce
a per-tool sandbox. Empty or customized tool lists, including restricted
research strategies, are rejected before launch. Keep credentials outside
the checkout and restrict access to the entire console.
