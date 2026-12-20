---
name: ascent
description: >-
  Create, enter, resume, or maintain an Ascent workspace connecting independent
  work targets. Use for ordinary tasks, including work confined to one linked
  target, when the starting or explicitly selected workspace directory contains
  .ascent.toml. Also use when that directory's README explicitly identifies it
  as an Ascent workspace; guide migration if the marker is missing. Explicit
  workspace creation or migration requests apply before a marker exists.
  Mentions in documentation or examples alone do not trigger this skill.
license: CC-BY-4.0 for the instructions and references; MIT for the scripts; copyright 2026 Taeha Shin and Yun Ji
---

# Ascent

An Ascent workspace coordinates work toward a shared objective across independently managed repositories and other targets.
It owns project-level knowledge, consequential decisions and their rationale, cross-target relationships, and coordination state.
Targets keep their own contents, guidance, history, and lifecycle; linking one does not absorb it into the workspace or grant permission to change it.

## Establish the workspace

Apply this workflow to ordinary tasks started in a workspace, including work confined to one linked target.
It also applies to explicit workspace creation, entry, resumption, or maintenance requests.
A workspace is identified by its marker, entered through its README, and kept in its existing layout.

### Identify the workspace

Identify a workspace by a regular `.ascent.toml` file directly in the selected directory.
The marker follows these rules:

- **Contents**: An empty file is valid; contents must be UTF-8 TOML within 2 MiB.
  The refinement hook reads `hook.include`, `hook.exclude`, `hook.unchanged_include`, `hook.instruction`, and `hook.preserve_default`.
  The Git publisher reads `publish.allow` and `publish.check`.
- **Symbolic links**: Resolve the selected directory's symbolic links before checking, so a linked directory and its original path identify the same workspace.
  The marker file itself must not be a symbolic link or directory.
- **No inference**: Do not search parent directories or infer marker-based identity from directory names, target links, Git, or an installation manager.
- **Errors**: An invalid or unreadable configuration is a workspace error, not evidence that the directory is an ordinary non-workspace.

### Workspaces without a marker

For an existing workspace without `.ascent.toml`, retain a supplemental entry path.
Either of these selects it:

- The README explicitly identifies the directory as an Ascent workspace.
- An explicit request asks to enter or resume the existing unmarked workspace.

Descriptions of Ascent and declarations quoted as examples do not identify the containing directory as a workspace.

This entry path does not activate the hook or authorize creating the marker during read-only work.
On it, take these steps:

1. Read and point the user to [the transition procedure](references/integration.md#transition-from-readme-declarations).
1. Use the existing README and linked records for the authorized task.

### Start from the README

Start from the identified workspace's README.
The README explains the objective and scope, the targets' roles and relationships, and where current knowledge and work records live.
No fixed declaration sentence or Markdown format is required.
A subworkspace used as a direct session entry point also has its own `.ascent.toml` and links to its parent workspace in its README.
When working in the subworkspace, read that parent's README for the shared context.

### Layout and version control

A workspace's structure and tooling follow these rules:

- **Layout**: Use the existing layout.
  A common arrangement has a README and `targets/` links to independent work targets.
  Project records stay in README sections until separate documents are useful.
  Do not create empty folders or impose a fixed record schema.
  When the marker lists `hook.include`, add each new record location to it and keep preserved folders out, as [the hook guide](references/hooks.md#choosing-a-workspace-list) describes.
- **Preserved material**: Declare in the README any folder that preserves material as received, such as user-provided originals, so that later edits leave its contents unchanged.
- **Version control**: Create new workspaces as ordinary directories by default; Git initialization is optional.
  Project coordination records generally have less need for version control than code, and this default favors fast iteration with an agent.
  Connect codebases as independently versioned targets.
  A workspace may itself be a repository when its purpose calls for versioned records or collaboration through Git.
  Preserve that choice for existing workspaces.
- **Workspace managers**: If the user has a workspace manager, follow its existing discovery and installation conventions; Ascent does not require one.

When migrating an existing workspace policy to this skill, read [the integration guide](references/integration.md) for the entry path, responsibilities and marker transition.

### Collaborate in a Git workspace

Before preparing changes, find and follow the contributor contract through the workspace's entry documents.
The team sets its cadence, approval and review route, and any claims on shared resources.
Worktrees and publication follow these rules:

- **Concurrent writers**: Give concurrent writers separate worktrees for editing, staging, and publication.
- **Successive sessions**: Successive sessions can reuse one worktree and share its pending refinement paths.
- **Other checkouts**: Other checkouts receive records when they integrate the published revision.
- **Publication**: When configuring direct publication, checking outgoing records, or setting up the same command in CI, read the [Git publishing guide](references/publishing.md).

## Enter or resume work

Before acting, recover the project context from the workspace records, reassess the guidance the next work needs, and locate each target through its link.

### Recover the context

Before acting, including on work confined to one target, take these steps:

1. Read the README and follow the relevant current knowledge and work records.
1. Recover confirmed findings, applicable decisions, open questions, next actions, and source locations from those records rather than relying on an earlier chat.
   A recorded proposal or unfinished plan is not evidence of an applied change.
1. When a missing source or uncertain current condition could change the next action, inspect the necessary original material.

### Reassess applicable guidance

The recovered context shows the workspace's purpose and the kind of work that resumes next.
That work may be analysis, record writing, source citation, or changes to a target.
Once the recovered context shows that work, take these steps:

1. Reassess which instructions and skills apply to it, including what global instructions direct for it.
1. Read them then, even when the current task only organizes records or plans, so they shape that organization and planning.

Whenever later work takes on a new kind of action or moves to another target, reassess again.

This workflow marks when to reassess but does not decide which guidance applies.
Neither this workflow nor the workspace records replace global instructions, the guidance they direct, or a target's own guidance.

### Work with targets

- Resolve each target's actual location through the workspace's links and follow the target's applicable guidance.
- Create additional checkouts and worktrees of target repositories outside the workspace directory; link to them from the workspace when needed.
- Keep target-specific commands, code, tests, reusable usage guidance, and source history in the responsible target.
- Keep project-wide objectives, cross-target reasoning, and coordination in the workspace, with links to target-owned material.
- Treat a broken link as an unresolved location or access issue, not as a reason to reconstruct the target from a summary.

## Maintain knowledge and continuity

When authorized work produces knowledge needed later, consequential decisions, or meaningful state changes, update the relevant existing documents before concluding or changing phase.
This workflow decides what the records hold and when they change, not how documents are divided, nested, or linked.
When a document-structure skill or guideline is available, use it together with this workflow whenever record content is added, moved, or removed.
An optional hook can prompt this maintenance at set intervals, as the [optional refinement trigger](#optional-refinement-trigger) describes.

### Record roles

Keep reusable project knowledge canonical, and distinguish these record roles:

- **Current state**: Describes presently confirmed facts, active work, unresolved questions, next actions, and material validation limits.
  Consolidate it as conditions change and link to supporting history and applicable decisions.
- **History**: Preserves dated work, validation, and observations with the conditions and limitations needed to interpret them.
  Keep original observations identifiable and make later corrections or follow-up findings explicit.
  Validation records retain the behaviors checked, results, limitations, and necessary reproduction conditions.
- **Consequential decisions**: Retain what was chosen and why, with material alternatives or trade-offs, scope, constraints, and reconsideration conditions when relevant.
  Make the current status and any superseding decision explicit while preserving the earlier rationale.
  When first recording consequential decisions or reviewing how they are recorded, consider adopting [Markdown Architectural Decision Records (MADR)](https://adr.github.io/madr/).
  Weigh it against the workspace's existing conventions and the needs of its readers.

These roles may be separate sections in one file or separate documents.
Link their canonical locations instead of repeating detailed accounts in each one.
Keep knowledge and necessary evidence, while allowing current-state prose to be rewritten as the current account rather than becoming an append-only changelog.
Preserving history does not require copying full transcripts or keeping all historical detail in current state.

### Corrections and time scope

When a later check overturns an earlier result, handle each role as follows:

- **Current state**: Update it with the new conclusion and its limits.
- **History**: Preserve the earlier observation with its original conditions, and link the new evidence.
- **Decisions**: If a consequential decision depended on that result, mark whether it still applies or has been superseded; do not erase its original rationale.

These rules keep the time scope of each statement clear:

- **Present tense**: Use present-tense descriptions only when their applicable time is clear from the section, surrounding context, or stated scope.
  A dated historical section may describe conditions within that period in the present tense, but must not imply that they still hold.
- **Moved or updated passages**: When moving or updating a passage, preserve its temporal scope.
- **Ambiguous periods**: Clarify an ambiguous observation period rather than requiring a date on every sentence.

### Attributing decisions

Keep confirmed findings, assumptions, proposals, and open questions distinguishable.
Keep what a person said, including the reasons and the scope they gave, distinguishable from the agent's interpretation, proposals, and defaults.

When attributing a decision, apply these rules:

- **Source**: Check the person's own words in the context of the question they answered.
  If the original exchange is unavailable, limit attribution to what the surviving records support.
- **Scope**: Preserve who proposed or decided what, its scope, and whether it was tentative.
- **Interpretation**: Leave reasons and implications the person did not state or confirm as interpretations.

### Selecting what to record

- **Operational state**: Checking operational state does not by itself warrant recording it.
  Do not routinely persist readily queryable facts, such as whether commits have been pushed, a working tree is clean, or a device is connected.
  Query their authoritative sources when needed.
  When such state matters to the user, such as an unpushed commit, report it in the response and record only the commit and its validation.
- **Historical observations**: Retain a historical observation only when it explains a consequential decision, result, or unresolved obstacle that current state alone cannot recover.
  Include the relevant time, scope, and evidence.
  Apply this criterion to temporary failures, device paths, installation details, execution results, and approval history as well.
- **Evidence locations**: Keep a path, command, or artifact location that a retained record needs as evidence or for reproduction.
  One that no retained record refers to is not worth keeping on its own.
  Possible usefulness to a later session alone is insufficient.

### Machine-specific observations and code

- **Machine identity**: When retaining machine-specific observations, identify the machine by name and state the observation's scope.
  If its identity cannot be established, mark it as unknown rather than guessing.
- **Placement**: Do not place machine-specific paths, installation state, or execution history in target repository code, documentation, or configuration.
  Keep necessary observations in the workspace's relevant records.
  Target repositories retain generalizable environment requirements, reproduction conditions, and compatibility constraints.
- **Code**: Store maintained implementation and analysis code in the responsible versioned target.
  Result records link to the code revision and retained inputs instead of becoming a parallel source archive.

### Reachability and maintenance scope

- Keep records reachable from the README so another session can continue without the original conversation.
- Update existing content before adding documents.
- If the records already capture the relevant knowledge accurately and coherently, finish without rewriting them or adding a maintenance report.
- Keep document maintenance within the authorized task scope; read-only review does not authorize edits merely because continuity would benefit.

### Optional refinement trigger

The workflow does not require automation.
When asked to configure or troubleshoot the bundled Codex and Claude Code document-refinement hook, read [the hook guide](references/hooks.md).
The hook supplies a bounded opportunity to apply the principles of [maintaining knowledge and continuity](#maintain-knowledge-and-continuity).
It does not grant permissions, conclude a task, or mandate a new report.

## Temporary departures from a baseline

Temporary changes to an agreed baseline are tracked from the moment they are made until their restoration is confirmed.

### Make and restore a departure

When later work relies on an explicitly documented or agreed baseline, account for temporary departures that the agent makes or asks the user to make.

1. At the time of the change, identify its purpose, when it should end and any established restoration procedure.
1. Before completing the work or handing it off, restore the affected conditions within the authorized scope.
   Use the established restoration procedure when one is available.
   Respect explicit exceptions to restoration and intervening user changes.
   Do not blindly restore an earlier snapshot.
   - If restoration lies outside the authorized scope, ask the person who must perform it to restore the affected conditions and confirm the result.
   - If subsequent work still needs the departure, agree on its continued use and restoration point instead of silently treating it as the new baseline.

### Confirm restoration

Confirm only the affected conditions.

1. Check restoration using direct evidence or the responsible person's report as appropriate, and distinguish those evidence sources.
   Do not infer restoration from silence or the end of a session.
1. If restoration remains unconfirmed at closeout, ask about that known departure.
   Retain only the unresolved condition and its implications for continuation.
1. Once resolved, remove the condition from current work records.
   Retain history only under the criteria in [selecting what to record](#selecting-what-to-record).

This responsibility does not require routine reapproval of an unchanged baseline or speculation about unreported external changes.
Recheck when a known change, relevant observation, or established procedure warrants it.
