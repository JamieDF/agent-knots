"""Request body models for the cockpit web API.

Kept in one module (rather than split per-router) since several are
small and shared across more than one router (e.g. ToggleRequest is
used by both mcp.py and workflows.py) — module-level so FastAPI can
resolve them at import time regardless of which router imports them.
"""


from pydantic import BaseModel


class SaveSettingsRequest(BaseModel):
    # The setup wizard also creates/updates a named default profile.
    # None preserves the legacy settings-only behavior for other callers.
    provider_name: str | None = None
    default_model: str = "openai/gpt-4o-mini"
    api_key: str = ""
    base_url: str = ""
    default_mode: str = ""
    runtime: str = ""
    # None = preserve existing value. Unlike the string fields above,
    # 0 is a meaningful real value here (never auto-purge), so the
    # empty-string-means-preserve convention doesn't fit.
    wastebin_retention_days: int | None = None
    # None = preserve. "" is meaningful and distinct from None: it
    # clears an override and puts workspaces_root() back on its default.
    workspaces_root: str | None = None
    # None = preserve. Validated against settings.FINISH_ACTIONS /
    # FINISH_WHEN in the route rather than typed as an enum here, so a
    # bad value gets a readable message instead of a 422 schema dump.
    finish_action: str | None = None
    finish_when: str | None = None
    merged_cleanup: str | None = None


class CreateSessionRequest(BaseModel):
    prompt: str = ""
    mode: str = "agent"
    task_id: str | None = None
    project_id: str | None = None


class AttachSessionRequest(BaseModel):
    task_id: str | None = None
    create_title: str = ""
    project_id: str = ""


class HandoffSessionRequest(BaseModel):
    project_id: str
    task_id: str | None = None
    create_title: str = ""
    mode: str = "assistant"
    prompt: str = ""


class CheckpointRequest(BaseModel):
    label: str = "checkpoint"


class AutonomousRequest(BaseModel):
    on: bool


class CreateTaskRequest(BaseModel):
    title: str
    description: str = ""
    priority: str = "medium"
    status: str = "draft"
    project: str = ""
    tags: list = []
    acceptance_criteria: list = []
    review_gate: str = "manual"
    dependencies: list = []
    out_of_scope: list = []
    required_credentials: list = []
    steps: list = []  # step title strings
    parent: str = ""  # the task this one is part of
    auto_dispatch: bool = False
    container_image: str = ""
    container_network: str = ""


class UpdateTaskRequest(BaseModel):
    title: str | None = None
    status: str | None = None
    priority: str | None = None
    assign: str | None = None
    description: str | None = None
    tags: list | None = None
    acceptance_criteria: list | None = None
    steps: list | None = None  # list of step title strings
    review_gate: str | None = None
    dependencies: list | None = None
    out_of_scope: list | None = None
    required_credentials: list | None = None
    parent: str | None = None  # "" clears it
    auto_dispatch: bool | None = None
    container_image: str | None = None
    container_network: str | None = None
    force_gates: bool = False


class ToggleCriterionRequest(BaseModel):
    criterion: str
    met: bool


class DraftTaskRequest(BaseModel):
    title: str


class ToggleRequest(BaseModel):
    enabled: bool


class UpdateRoleRequest(BaseModel):
    model: str | None = None
    provider: str | None = None
    trigger: str | None = None
    prompt: str | None = None
    enabled: bool | None = None


class ReviewApproveRequest(BaseModel):
    task_id: str
    file: str | None = None  # omitted = every file still pending for this task
    # True while other files are still unapproved on the review screen:
    # commit this one but leave the task in review.
    keep_open: bool = False


class ReviewDiscardRequest(BaseModel):
    task_id: str
    reason: str = ""


class ReviewRejectRequest(BaseModel):
    task_id: str
    file: str | None = None  # omitted = every file still pending for this task
    reason: str
    # Files already approved (and committed) earlier in this same
    # review pass — the frontend already knows this from its own prior
    # approve calls. Folded into the feedback message sent back to the
    # agent so a mixed pass ("this one's fine, that one isn't") reads
    # as one coherent note instead of the agent only hearing about the
    # rejection.
    approved_files: list[str] = []


class UnlockVaultRequest(BaseModel):
    passphrase: str


class AddCredentialRequest(BaseModel):
    id: str
    description: str = ""
    tags: list = []
    value: str


class AddProviderRequest(BaseModel):
    name: str
    model: str = ""
    api_key: str = ""
    base_url: str = ""


class ProbeProviderModelsRequest(BaseModel):
    base_url: str = ""
    api_key: str = ""
    provider_name: str = ""


class UpdatePolicyRequest(BaseModel):
    enabled: bool | None = None
    value: str | None = None


class AddMcpServerRequest(BaseModel):
    name: str
    url: str = ""


class SaveIntegrationsRequest(BaseModel):
    phone_push: bool | None = None


class CreateToolRequest(BaseModel):
    name: str
    description: str = ""
    command: str
    parameters: list = []  # list of {name, type, description}


class UpdateToolRequest(BaseModel):
    description: str | None = None
    command: str | None = None
    parameters: list | None = None


class CreateWorkspaceRequest(BaseModel):
    id: str | None = None  # omitted = slugify from name, deduped
    name: str
    description: str = ""
    # A clone URL or a local path. With managed=True this is the clone
    # *source* and the workspace's actual repository path is derived
    # under config.workspaces_root(); with managed=False it's used
    # as-is, the pre-managed-workspaces behaviour.
    repository: str = ""
    # Defaults to False so the API keeps behaving exactly as it did for
    # every existing caller — a path passed here is still used verbatim
    # unless someone explicitly asks for a managed clone. The
    # *product* default lives in the create-workspace dialog, which
    # sends managed=true; that's the default a user sees, and it
    # doesn't come at the cost of silently cloning under scripts, the
    # CLI, or the test suites.
    managed: bool = False
    # Only consulted for a managed workspace created with no repository:
    # `git init` the new empty folder. Off by default — Review works
    # without git, so an empty workspace has no need of it.
    init_git: bool = False
    # Import tasks from the repo's .agent-knots/playground.yaml, if it
    # has one. Off by default and opt-in per request: a repo you cloned
    # should not be able to put items on your board unasked.
    seed_tasks: bool = False
    runtime: str = ""
    container_image: str = ""
    container_dockerfile: str = ""
    container_network: str = ""
    container_memory: str = ""
    container_cpus: float = 0.0
    provider: str = ""
    # "" = inherit the global default (settings.finish_*).
    finish_action: str = ""
    finish_when: str = ""
    tags: list = []
    auto_assign: bool = False
    max_concurrent: int = 2
    custom_instructions: str = ""
    read_repo_instructions: bool = False


class PushBranchRequest(BaseModel):
    branch: str
    remote: str = "origin"


class UpdateWorkspaceRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    # Rejected outright for a managed workspace — that path is ours.
    # `managed` and `source` are deliberately absent: a workspace can't
    # be converted between modes by a PATCH, since that would mean
    # moving or abandoning real code on disk.
    repository: str | None = None
    runtime: str | None = None
    container_image: str | None = None
    container_dockerfile: str | None = None
    container_network: str | None = None
    container_memory: str | None = None
    container_cpus: float | None = None
    provider: str | None = None
    finish_action: str | None = None
    finish_when: str | None = None
    tags: list | None = None
    auto_assign: bool | None = None
    max_concurrent: int | None = None
    archived: bool | None = None
    custom_instructions: str | None = None
    read_repo_instructions: bool | None = None


class PreviewPortRequest(BaseModel):
    port: int


class SaveContainerSettingsRequest(BaseModel):
    default_runtime: str | None = None  # "inprocess" | "container"
    engine: str | None = None           # "auto" | "docker" | "podman"
    default_image: str | None = None
    network_mode: str | None = None     # "isolated" | "bridge" | "none"
    memory_limit: str | None = None
    cpu_limit: float | None = None
    pids_limit: int | None = None
    auto_build_sandbox: bool | None = None


class BuildContainerImageRequest(BaseModel):
    workspace_id: str | None = None
    force: bool = True
