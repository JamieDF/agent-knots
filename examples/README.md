# Examples

Task and vault-template examples to copy and adapt. Project and session
files are legacy format references. Current agent-knots does not import
them.

## Layout

```
examples/
├── tasks/
│   ├── bug-fix.yaml          # Single bug-fix task
│   ├── feature-add.yaml      # New feature with acceptance criteria
│   ├── refactor.yaml         # Refactor task with risk assessment
│   └── multi-step-plan.yaml  # Complex task with sub-tasks
├── projects/
│   ├── monorepo.yaml           # Legacy project format reference
│   └── polyrepo-monorepo.yaml  # Legacy multi-repo format reference
├── templates/
│   ├── README.md             # How to use vault templates
│   ├── github.json           # GitHub PAT templates
│   ├── aws.json              # AWS credential templates
│   ├── jira.json             # JIRA API templates
│   ├── tavily.json           # Tavily search API templates
│   ├── openai.json           # OpenAI / OpenAI-compatible API key templates
│   └── anthropic.json        # Anthropic API key templates
└── sessions/
    └── sample.jsonl          # Legacy event stream reference
```

## Quickstart

```bash
# Create a workspace
agent-knots project create my-app \
    --name "My App" \
    --repo "git@github.com:me/web.git"

# Tasks live in ~/.agent-knots/state.db. The YAML files here are
# reference examples of a well-specified task, not files to import.
# Create the feature-add example from the CLI (or ask the lead for it):
agent-knots task create "Add user notification preferences" \
    --project my-app --priority medium \
    --criteria "Users can choose email, in-app, both, or neither"

# Add a vault template from this library
agent-knots vault template add github/personal --name gh_cli_env \
    --env "$(jq -c '.templates.gh_cli_env.injection.env' examples/templates/github.json)"
```

Task create and edit forms omit `required_credentials`. Workspace and
playground manifest imports can populate the field, and sessions then apply
env-mode templates for those credentials.

See [`docs/quickstart.md`](../docs/quickstart.md) for the full CLI
walkthrough, and [`templates/README.md`](templates/README.md) for what
vault templates can and can't do today. The current event schema lives in
`src/agent_knots/events.py`.
