# Ascent

Ascent is a workspace workflow for maintaining knowledge, decisions, and coordination toward a shared objective across independently managed repositories and other work targets.
A workspace is a project context, not a replacement for its targets' own contents or history.

Ascent is designed around workspaces that are ordinary directories by default.
Project coordination records generally have less need for version control than code, so this default favors fast iteration with an agent.
Connect codebases as independently versioned targets.
A workspace may itself be a repository when its purpose calls for versioned records or collaboration through Git.

## Start

Use Ascent through its agent skill:

1. Install [the Ascent skill](skills/ascent/SKILL.md) with your agent's skill installer, or place that directory in its supported skill location.
   The skill is self-contained and does not require a particular installation manager, agent product, or research workflow.
1. Ask the agent to create an Ascent workspace for an objective, resume an existing workspace, or reconcile its project documents.

The skill also applies to ordinary work started in a directory containing `.ascent.toml`, including work confined to one linked target.
An existing workspace explicitly identified in its README remains a supplemental agent entry path.
If its marker is missing, the skill points to the transition procedure.
When replacing an existing workspace policy, follow [the integration guide](skills/ascent/references/integration.md) to preserve its entry path and environment-specific requirements.

## Workspaces

An existing folder becomes an Ascent workspace by adding an empty `.ascent.toml` file at its root.
The file is the explicit workspace marker and holds workspace settings in TOML.
The optional publisher and refinement hook read separate settings from the marker.
See the skill's [workspace policy](skills/ascent/SKILL.md#establish-the-workspace) for identity, links, and configuration rules.

A workspace's README and layout follow these rules:

- **README**: Keep the objective, target relationships, and links to current work records reachable from the README.
  Marker-based identification does not depend on its wording or formatting.
- **Layout**: Use the existing layout.
  A small workspace can keep current state, history, and consequential decisions in separate sections of one file.
  The skill defines their responsibilities and how they connect without requiring a fixed folder template.

When you first record consequential decisions or review how you record them, Ascent recommends considering [Markdown Architectural Decision Records (MADR)](https://adr.github.io/madr/).
Each record captures a problem, the options considered, the choice and its rationale.

## Publish Git workspace records

Teams can give concurrent writers separate worktrees and configure which committed records may be published directly.
The [Git publishing guide](skills/ascent/references/publishing.md) covers the marker settings, the outgoing commit and path preview, and the check shared by CI and the fast-forward push.

## Optional document refinement hook

[The Codex and Claude Code hook](skills/ascent/references/hooks.md) detects changes to selected project documents and requests one focused refinement pass every N changed turns.
The default is five; it is configurable.
By default the current agent performs the pass within the task's existing permissions.
No additional model, service, or network dependency is required.

A user can define several hooks with their own intervals and instructions.
A hook can also add unchanged documents that link to the changed ones.
Set `delegate = true` on a hook to request one subagent for the combined pass when permitted and available.

The hook recognizes `.ascent.toml` in the event's current directory and validates its TOML before observation.
It supports a symbolic workspace entry, skips independent targets and symbolic document links, and stores file hashes and a workspace counter outside the workspace.
It never edits project documents itself.
Read the hook guide for document scope, registration, native trust, and limitations before enabling it.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for the requirements on changes, including scope and placement, hook constraints, checks, and the Markdown and licensing procedures.
The implementation uses Python 3.11 or later and the standard library.
This repository was created with AI assistance; review the skill and hook before using them.

## License

The license depends on the kind of file.

| Files | License |
| --- | --- |
| Scripts and their tests | MIT License |
| Documentation, including skill instructions and reference documents | CC BY 4.0 |
| Repository configuration | CC0 1.0 public domain dedication |

[`REUSE.toml`](REUSE.toml) assigns each path its license and copyright holders, following the [REUSE](https://reuse.software/) specification.
The license texts are in [`LICENSES/`](LICENSES/).
