# Document refinement hook

Read this when installing, configuring, or troubleshooting the optional hook.
This guide covers the hook's behavior and the content and schedules of its requests.
It also covers document selection, saved state, setup, verification, and the JSON output of a manual diagnosis.
The implementation is [scripts/ascent_hook.py](../scripts/ascent_hook.py), requiring Python 3.11+ with no third-party packages.
It accepts the command-hook contracts of [Codex](https://learn.chatgpt.com/docs/hooks) and [Claude Code](https://code.claude.com/docs/en/hooks).

## Behavior and scope

The hook reads paired events, recognizes only marked workspaces, and counts turns and subagent runs that changed selected documents.
It requests refinement at set intervals and never edits documents itself.

### Events and failures

Register the script for `UserPromptSubmit` and `Stop`, and for `SubagentStart` and `SubagentStop`.
The subagent events let the hook count edits that a background subagent makes after its parent's turn has ended.
It handles events as follows:

- **Input and output**: It reads one event JSON object from stdin; valid continuations are JSON on stdout.
- **Turn identifiers**: Both turn events must carry the same non-empty session and per-turn identifiers: `session_id` with `turn_id` for Codex or `prompt_id` for Claude Code.
  When both turn fields are supplied, a non-empty `turn_id` takes precedence.
  A missing or invalid identifier skips observation rather than guessing a turn from the transcript.
- **Subagent identifiers**: Both subagent events must carry the parent's `session_id` and the same non-empty `agent_id`.
  Their turn fields differ between hosts and are not used.
- **Failures**: Other events, malformed input, unavailable files, invalid state, lock timeouts, and plan mode fail open without requesting continuation.
  Subagent events never request continuation.
  Diagnostics go to stderr without copying the prompt, transcript, or file contents.

### Workspace recognition

The event's `cwd` must itself contain `.ascent.toml`, following the skill's [workspace policy](../SKILL.md#establish-the-workspace).
Recognition follows these rules:

- **No README fallback**: The hook does not recognize README declarations alone.
  The agent retains them as a supplemental entry path and points to the [transition procedure](integration.md#transition-from-readme-declarations) when the marker is missing.
- **Validation order**: The hook checks the marker, then validates its configuration before reading documents or accessing saved state.
  Invalid TOML, invalid UTF-8, an oversized or unreadable config, or a non-regular marker skips observation without changing saved state.
- **README role**: The hook does not require or read a README to identify the workspace.
  A README is still part of the agent workflow and is observed as a document when selected.
- **Session start**: Start the session in its marked workspace.
  A session started directly in an independent target is outside scope unless that target has its own marker.
- **Symbolic entries**: Different symbolic workspace entry paths share one counter through their resolved path.
- **Boundary**: The scope is coordination, not authentication or a sandbox boundary.

### Counting and requests

Each turn is observed as follows:

1. On `UserPromptSubmit`, snapshot selected Markdown documents.
1. On `Stop`, compare hashes, including added and removed files.
   Count the turn once if selected documents changed, including changes handed over by [subagent runs](#subagent-runs).
   Repeated events for the same turn are deduplicated.
   The hook skips a `Stop` with `stop_hook_active` set.
1. Check whether the count has passed a multiple of `--interval N` (default `5`) since the last request, even if this turn changed nothing.
   If a request is due and has paths to list, return one focused request covering changes since the last request.
   The count never resets, so a request that had to wait for a `Stop`, as [subagent runs](#subagent-runs) can cause, leaves the next boundary where it was.

A workspace's count and changed paths are shared across sessions under an OS file lock.
The request treats every accumulated path as in scope, whichever session changed it, because refinement serves the workspace's records.
It lists removed documents separately, so that only the links and summaries still referring to them are checked.
Paths that are no longer selected are omitted.

The last dispatched request remains identifiable in state; dispatch does not prove the model performed refinement.
The script never calls a model or edits project documents.
The continuation preserves the original task's scope and permissions and does not require a wrap-up or a separate refinement report.

The request's wording, and how a workspace changes it, are described in [request text](#request-text).
A user can schedule requests at several intervals, each with its own instruction, as [several hooks](#several-hooks) describes.

### Subagent runs

A subagent emits `SubagentStart` and `SubagentStop` instead of turn events, and a background subagent can keep editing after its parent's `Stop`.
Without the subagent events, such edits fall into the next turn's baseline and are never counted.
At `SubagentStart`, the hook saves a snapshot of selected documents for that `agent_id`.
A repeated start keeps the first snapshot.

The order of the stop events affects how changes enter the [shared count](#counting-and-requests).

| First event | Parent turn | Subagent run |
| --- | --- | --- |
| `SubagentStop` while the turn is open | The parent's `Stop` counts the handed-over changes together with the turn, once. | The hook compares the run's snapshot with the current documents and hands changed paths to the open turn. |
| Parent's `Stop` while the run is active | If the selection is unchanged, the turn also counts edits the run made before the turn's baseline. | With the same selection, the hook advances the run's snapshot to the parent's `Stop` snapshot to avoid double counting. |

At `SubagentStop`, if no parent turn is open, changes since the run's latest snapshot count as one changed turn.
If that reaches a hook's boundary, the request waits for the next observed `Stop` in the workspace, even if that turn changes nothing.
A block decision on `SubagentStop` would keep the subagent running instead of reaching the parent.

A turn handed a run's paths but ending without `Stop`, such as an interrupted one, passes the count on to the session's next turn.
A turn whose own selection changed still counts the runs handed to it.
A `SubagentStop` without a recorded start, a run whose selection changed, and an unchanged run are not counted.

## Request content and schedules

A request need not follow a single schedule or the default guidance.
A user can define several hooks, and a hook can add unchanged documents that link to the changed ones.
A workspace and a user can also change the guidance that a request carries inside its fixed frame.

### Several hooks

A user can define several hooks to ask for different kinds of refinement at different rates.
For example, a frequent hook can check each changed record, and a rarer one can compare records with their summaries.
`--hooks-file PATH` names a TOML file that defines them:

```toml
[hooks.small]
interval = 5
instruction_file = "small.txt"

[hooks.large]
interval = 20
instruction_file = "large.txt"
delegate = true
```

The hooks are scheduled as follows:

- **Shared count**: Every hook uses the workspace's one count of changed turns and is due at the multiples of its own interval.
  The example's hooks are due together at 20, 40, and so on.
- **One request**: Hooks due at the same `Stop` share one request, which lists each document once with the hooks that selected it.
  Each hook's instruction applies only to the documents that list that hook.
- **Delegation**: If any hook contributing documents sets `delegate = true`, the request asks the current agent to delegate the entire pass once.
  The example first requests delegation at 20 when the large hook contributes.
  A due hook with no documents has no effect on delegation.
- **Paths**: A hook lists the paths changed since its own last request.
  A path that a frequent hook already listed therefore still reaches a rarer one.
- **New hooks**: A new hook starts at the last multiple of its interval, so its first request comes at the next one.
  It lists the earlier changes of that cycle only as far as other hooks still hold them.
- **Edited intervals**: After an edit, a hook is due when a multiple of its new interval has passed since its last request.

The file is read as follows:

- **Path**: After expanding `~`, the option's path must be absolute and resolve to a regular file of UTF-8 TOML, at most 64 KiB.
- **Names**: A table's name identifies its hook's schedule in saved state, so a renamed hook starts as a new one.
  A name has up to 32 letters, digits, hyphens, and underscores, and starts with a letter or digit.
- **Settings**: `interval` is a positive integer.
  `instruction_file` is optional and names a file under the rules of [`--instruction-file`](#request-text).
  A relative path resolves against the folder of the hooks file as the option names it.
  `expand` and `extra_budget_kib` add [unchanged documents](#unchanged-documents).
  The optional `delegate` boolean defaults to `false`, leaving delegation up to the other contributing hooks.
- **Limits**: A file defines 1 to 16 hooks, and any other table or setting is an error.
- **Sole source**: `--interval` and `--instruction-file` define a single hook and cannot be combined with `--hooks-file`.
  A registration that combines them skips every event.
- **Failures**: A missing or invalid hooks file, or an invalid instruction file of any hook, skips observation for that event.
  Saved state stays unchanged.
  Like the instruction file, the hooks file is read at each event and only for a marked workspace.
- **Other registrations**: Registrations that name other hooks for the same workspace, such as another host's, share the count.
  Give a name the same settings in every file that uses it.
  A hook that no event has named for 30 days loses its schedule.

### Unchanged documents

A change can leave another document stale without editing it, such as a summary of the changed record.
A hook in a [hooks file](#several-hooks) can therefore add unchanged documents that link to its changed or removed ones:

```toml
[hooks.medium]
interval = 20
instruction_file = "medium.txt"
expand = "backlinks"
extra_budget_kib = 100
```

The additions are chosen as follows:

- **Links**: The hook adds selected documents whose Markdown links point directly at one of its changed or removed paths.
  The hook resolves paths relative to the linking document, ignoring fragments and opening no destinations.
  Link text can contain balanced brackets, and inline destinations can contain balanced or escaped parentheses.
  The hook skips image destinations and examples in inline link titles, code spans and code blocks.
  Within a list, code indentation starts at the item's content column.
- **Budget**: `extra_budget_kib` is required and bounds the bytes of unchanged documents that one request adds for the hook.
  Changed and removed paths are outside it, and each of the hooks due together spends its own budget.
  The example's 100 KiB only illustrates the setting.
  Choose a value by how much a pass should read, and raise it when candidates keep waiting.
- **Workspace limit**: `hook.unchanged_include` in `.ascent.toml` narrows which selected documents any hook may add.
  It takes the patterns of [selected documents](#selected-documents).
  Omitting it leaves every selected document eligible, and an empty list turns additions off.
- **Modes**: `expand` is `"none"` by default, and a value other than these two is an error.
  The single hook of `--interval` adds nothing.

The hook tracks waiting additions as pairs of a candidate document and a source it links to.
At the next request, waiting candidates come first in queue order.
A waiting candidate must still be unchanged, eligible, and linked to its source.
An eligible source that has not changed again returns with the candidate as evidence within the same budget.

The hook can split checks across requests if a candidate and all its sources together exceed a full budget.
The hook first checks whether the candidate fits the full budget alone or with one source.
For the remaining budget, the hook considers the addition as a whole, including sources grouped with the candidate.
Files already listed cost nothing extra.
The document budget determines which additions can proceed.

| Fits the full budget | Fits the remaining budget | Document budget decision |
| --- | --- | --- |
| No | &mdash; | Skip this addition and list the candidate in `oversized`. |
| Yes | No | Queue the affected pairs in `deferred`, subject to the [queue limit](#saved-state). |
| Yes | Yes | Allow the addition within the document budget. |

A candidate can fit with one source and still appear in `oversized` for another.
A shortage of [metadata space](#saved-state) can also defer an addition that fits the document budget.

For an unchanged document, the request gives a reason in place of `changed`.
Each reason limits what the pass can do for that hook.

| Reason | Meaning | Scope of the pass |
| --- | --- | --- |
| `links_to` | The added document links to the listed changed or removed documents. | Check only its claims about those sources. |
| `context_for` | The source returns as evidence for the listed documents. | Use it as evidence without editing it on that basis. |

If the same hook gives both reasons for a document, check only its claims about the `links_to` targets.
A link only names a candidate, so the pass decides whether the document's text depends on the change.

### Request text

The refinement request places guidance that a workspace and a user can change inside a fixed frame.
The script keeps the frame and the default guidance as constants near its top.

The frame asks for one focused pass within the existing task and permissions, with every accumulated path in scope.
After the guidance, it limits the pass.
Removed documents need only their links and summaries checked.
The hook authorizes no writes for a read-only task, no edits to independent targets, and no work beyond the listed documents.
The workspace path and the changed and removed paths follow as data.

Without a workspace instruction, the guidance is this default:

```text
Follow the Ascent skill's guidance on maintaining knowledge and continuity, and first reassess which instructions and skills apply to this record work.
Replace or remove content that this guidance says not to record, such as readily queryable pushed, merged, or in-progress status.
If no improvement is needed, finish without edits.
Do not run a general wrap-up or create a separate refinement report merely because this hook ran.
```

The default points to the skill rather than restating it.
It names the checks that passes have missed: reassessing applicable guidance, since refinement is record work, and removing readily queryable status.

A workspace sets its own guidance in `.ascent.toml`, which applies to everyone who works there.
For example, a workspace that keeps drafts of text later posted elsewhere can keep the default and ask passes to drop posted bodies.
The setting then reads as follows:

```toml
[hook]
instruction = "When a record says that a draft was posted, replace the draft's body with a link to the posted text."
preserve_default = true
```

The workspace settings determine which guidance precedes any user instructions.
`hook.preserve_default` defaults to `false` and has no effect without `hook.instruction`.

| `hook.instruction` present | `hook.preserve_default` | Guidance in order |
| --- | --- | --- |
| No | &mdash; | Default |
| Yes | `false` or omitted | Workspace |
| Yes | `true` | Default, then workspace |

The request labels the workspace text `Workspace instruction from .ascent.toml:` and states that it cannot extend the frame's permissions.
The following rules apply to both settings.

- **Validation**: The instruction must be a non-empty string of at most 4,000 characters, and `preserve_default` must be a boolean.
  An invalid value is a configuration error, like an invalid include list.
- **Timing**: Editing either setting does not advance the counter, and each request uses the settings in effect at the `Stop` that returns it.
- **Trust**: Whoever can edit `.ascent.toml` can change what passes are asked to do.
  In a shared workspace, review changes to the instruction as you would other agent guidance.

A user adds personal guidance with `--instruction-file PATH` in their own registrations, without changing any workspace.
For example, a user who reads Claude Code in focus view, which shows only a turn's last message, can register a file holding this text:

```text
Users may see only the last message of this turn, so end this pass by restating in full the answer you gave before it, then add one line on the refinement.
```

The option works as follows:

- **Position**: The user instruction follows whatever guidance the request already holds, the default, the workspace instruction, or both, and cannot replace it.
  The request labels it `User instruction from --instruction-file:`, and the closing limit names the instructions present.
- **Validation**: After expanding `~`, the path must be absolute and resolve to a regular file.
  The file must hold UTF-8 text, optionally with a byte-order mark, of at most 4,000 characters after trimming surrounding whitespace.
  Files larger than 16,064 bytes are refused before trimming rather than truncated.
- **Failures**: A missing, unreadable, oversized, empty, or invalid file skips observation for that event, and saved state stays unchanged.
  The hook reads the file only for a marked workspace, so sessions elsewhere are unaffected.
  A file that is briefly invalid, such as while an editor rewrites it, can leave that turn uncounted.
- **Timing**: The hook reads the file at each event, so an edit takes effect at the next `Stop` without changing the registered command.
- **Trust**: Editing the file changes what passes are asked to do without any host review of the hook command.
  Keep it where only its user can write.
- **Hosts**: Each host registers the hook separately, so a host can pass its own file or none.

A request from [several hooks](#several-hooks) can start with one delegation instruction before the usual opening.
Delegation then proceeds in these stages:

| Stage | Actor | Action |
| --- | --- | --- |
| Request | Hook | Asks the current agent to use one subagent with fresh context where possible. |
| Handoff | Current agent | Passes on the full request, applicable guidance, permissions and restrictions. |
| Pass | Subagent | Performs the pass directly, including authorized corrections. |
| Verification | Current agent | Verifies the result. |

If delegation is unavailable or prohibited, the current agent performs the pass itself.

Delegation can increase model usage and the parent still waits for the result.
The hook cannot grant permission to delegate or confirm that a subagent ran.
Before sharing a hooks file, check that every installation supports the settings it uses.
An older script that rejects `delegate` skips observation even when the value is `false`.

The combined request names the hooks in its instructions and data.
After the workspace's guidance, it labels the instructions `User hooks from --hooks-file:` and gives each due hook's instruction under its name.
Its data is one `Documents` object that maps each path to the hooks that list it, each with the reason `changed` or `removed`.
An [unchanged document](#unchanged-documents) carries its own reason, and the limits then say how far the pass may go in it.
The closing limit names the hook instructions in place of the user instruction.

## Selected documents and state

The hook observes a bounded set of documents and stores observation state outside the workspace.

### Selected documents

Default include patterns are `*.md`, `docs/**/*.md`, `records/**/*.md`, and `decisions/**/*.md`, relative to the workspace root.
These defaults deliberately omit other document locations, so that drafts, raw data, and unrelated folders neither count as changes nor stop observation.
List a workspace's own locations in its `.ascent.toml`, for example to include a folder that holds a root document's subdocuments:

```toml
[hook]
include = ["*.md", "design/**/*.md"]
exclude = ["design/**/facts.md", "design/**/recovered_*.local.md"]
```

For valid settings, the hook selects one include list before applying exclusions.

| `hook.include` present | `--include` supplied | Effective include list |
| --- | --- | --- |
| Yes | &mdash; | Workspace patterns |
| No | Yes | All `--include PATTERN` options for this registration |
| No | No | Default patterns |

Prefer the workspace list because a registration applies to every workspace.
The hook applies these rules to document selection.

- **Patterns**: A single `*` stays within a path segment; `**` spans zero or more directories.
  Patterns must be relative and cannot contain parent traversal.
  Both lists take string patterns with the same syntax.
  An empty include list is invalid.
- **Exclusions**: `hook.exclude` subtracts matching paths from the effective include list before reading or hashing files.
  Omitting it or setting it to `[]` keeps the full include selection.
  Requests also filter previously queued paths, including deleted files, against the current selection.
- **Selection changes**: A turn or subagent run whose selection differs between its two events is not counted, because the snapshots would differ without any edit.
  This covers editing either marker list during a turn and registering the events with different `--include` options.
- **Skipped paths**: Hidden directories, `targets`, dependency directories, symbolic links, and agent instruction files (`AGENTS.md`, `CLAUDE.md`) are skipped regardless of patterns.
  The hook maintains project knowledge, not agent instruction policy.
- **Configuration**: The `.ascent.toml` file is configuration, not a refinement document; changes to it do not advance the counter.
- **Traversal**: Directories that cannot contain a match for the selected patterns are not traversed.
  An unavailable directory within the selected scope still invalidates the snapshot rather than being treated as deleted documents.

Document edits are an observation signal, not proof of which actor made them or whether useful knowledge exists.
Read-only research with no document edits does not advance the counter.

### Choosing a workspace list

A workspace list names the project records whose changes should prompt refinement.
This is a narrower question than which Markdown files the workspace holds or which ones a structure check covers.
Choose the list as follows:

- **Records**: Include the locations of the current state, history, decisions, and knowledge that the workspace maintains.
- **Preserved material**: Leave out folders that the README declares as preserved as received, and archived records kept as they were.
  A refinement request would invite rewriting them.
  Name by its path an index that the workspace maintains inside such a folder.
- **Other material**: Leave out deliverables, test inputs and outputs, and other documents that are not project records, even when they are Markdown.
- **Structure-check exclusions**: A document left out of a structure check is usually outside the list as well.
  The converse does not hold, since archived records can follow a document model yet stay out of refinement.
- **Generated neighbors**: When authored records share a folder with generated Markdown, include the record location and exclude the generated names.
- **Keeping it current**: When work adds a record location to a workspace that lists `hook.include`, add it to the list in the same change.
  Documents in an unlisted location are not observed.

### Reusing document hashes

Opening every document at every event can delay a turn on network storage.
For each path the hook decides from its cache entry whether to read the file:

| Valid cache entry | Same byte count | Same modification time in nanoseconds | Hook action |
| --- | --- | --- | --- |
| No | &mdash; | &mdash; | Read the file |
| Yes | No | &mdash; | Read the file |
| Yes | Yes | No | Read the file |
| Yes | Yes | Yes | Reuse the last SHA-256 hash |

A timestamp change alone triggers a read but only a different hash counts as a content change.
The same read yields the document's links to other Markdown files, which the cache keeps for [unchanged documents](#unchanged-documents).

The hook still lists selected files on each event so that it detects additions and removals.
It also takes each file's byte count and modification time for that comparison.
Even when every hash matches, making these requests in sequence can exceed the host's timeout on network storage.
Up to eight workers share the work of listing directories, taking this metadata, and reading new or changed files.

An edit that preserves both size and modification time can go undetected, including on filesystems that round timestamps.
A cache hit also skips checking whether the file can still be opened.
A file that changes while it is read is read again, and the event is skipped only if it changes during all three attempts.
Use `--diagnose` for a full read that leaves the cache untouched.

### Saved state

The hook retains paths, file sizes, modification times, SHA-256 hashes, the count, hook names and schedules, turn, session and subagent identifiers, and request metadata.
It also retains the paths that each document's Markdown links point to.
There is no transcript collection, network call, or other stored document content.
State is stored and limited as follows:

- **Location**: State defaults to `$XDG_STATE_HOME/ascent` or `~/.local/state/ascent` on POSIX, and `%LOCALAPPDATA%/Ascent/state` on Windows.
  `--state-dir PATH` overrides it and must remain outside the workspace.
- **Separation**: Each workspace worktree has its own state keyed by its canonical directory.
  Sessions reusing that directory share its pending paths.
- **Hash cache**: A separate `hashes-v1.json` beside the worktree's `state.json` holds one snapshot, with each document's links, for reuse across sessions.
  Missing or invalid cache entries cause fresh reads.
  The cache is independent of the baselines used to compare each turn or subagent run.
- **Pruning**: Session and subagent snapshots older than 30 days and excess inactive entries are pruned, as are the schedules of hooks unnamed for 30 days.
  The workspace count persists, and a changed path persists until every remaining hook has listed it.
- **Earlier versions**: State from a version that reset its counter at each request is carried into the shared count at the next saved event.
  With a zero count, paths held by open turns wait for those turns.
  With a positive count, the old pending list can also contain earlier changes to the same paths, so the hook retains them all.
  Earlier versions cannot read the new state and skip their events.
  Before returning to an earlier version, move the workspace's state folder aside.

The hook applies separate limits to observation, queued additions, and saved state.

| Resource | Limit | When exceeded |
| --- | --- | --- |
| Single document | 2 MiB | Reject the entire snapshot |
| All selected documents | 16 MiB | Reject the entire snapshot |
| Documents per snapshot | 2,000 | Reject the entire snapshot |
| Link targets per document | 512 | Drop excess targets |
| Waiting candidate and source pairs per hook | 1,000 | Drop excess pairs |
| Saved backlink lists per request | 4 MiB shared equally among hooks adding backlinks | Defer additions that exceed the hook's remaining share |
| Entire saved state | 8 MiB | Skip the event and keep the previous state |

Documents with identical targets can share a backlink list in the [last dispatched request](#last-dispatched-request).
Additions deferred for lack of metadata space use the same queue as those that exceed the remaining [document budget](#unchanged-documents).

## Setup and verification

This topic covers registering the hook in a host's configuration and inspecting its local observation state with a manual diagnosis.
It also covers what the tests establish and the hook's known limitations.

### Registration

When an installation manager registers hooks, declare the events through it and follow its conventions instead of editing the host configuration directly.
Otherwise, use four command registrations pointing to the same script in the selected host's hook configuration, for example:

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python3 /absolute/ascent/skills/ascent/scripts/ascent_hook.py --interval 5", "timeout": 10}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "python3 /absolute/ascent/skills/ascent/scripts/ascent_hook.py --interval 5", "timeout": 10}]}],
    "SubagentStart": [{"hooks": [{"type": "command", "command": "python3 /absolute/ascent/skills/ascent/scripts/ascent_hook.py --interval 5", "timeout": 10}]}],
    "SubagentStop": [{"hooks": [{"type": "command", "command": "python3 /absolute/ascent/skills/ascent/scripts/ascent_hook.py --interval 5", "timeout": 10}]}]
  }
}
```

Apply these rules to the registrations, also when an installation manager declares them:

- **Merging**: Merge with existing registrations rather than replacing the user's hook file.
- **Interpreter**: Use an interpreter and quoted paths appropriate to the platform; `python3` is only an example.
- **Trust**: Codex requires native review/trust for new command definitions; registration does not grant it.
- **Subagent events**: The two subagent registrations can be left out, at the cost of missing edits by subagents that outlive their parent's turn.
- **Consistent options**: Change the interval, include, instruction-file, and hooks-file arguments consistently on all events, then reapply the definitions and review changed commands.
  Without a workspace list, mismatched include arguments leave every turn uncounted; mismatched intervals are not detected.

### Inspect local observation state

Run a manual diagnosis with the interpreter and options used by the host.
The diagnostic reports the requested settings and cannot detect disagreement between registrations.
Match the registered `--state-dir`, `--include`, `--interval`, `--instruction-file`, and `--hooks-file` options, as applicable.

```bash
python3 /absolute/ascent/skills/ascent/scripts/ascent_hook.py --diagnose /absolute/workspace
```

This mode does not read event input, create state or lock files, change counters, or request continuation.
See [Diagnostic output](#diagnostic-output) to interpret the status, hook settings, pending observations, and last dispatched request.

### Checks and limitations

Tests exercise the script with isolated workspaces and event payloads, including count persistence, repeated events, target exclusion, concurrent sessions, and malformed state.
These establish script behavior, not live host callback delivery or the quality of the model's resulting document edits.
Verify delivery of a matching `UserPromptSubmit` and `Stop` pair, and of a `SubagentStart` and `SubagentStop` pair when registered, in the installed host before relying on the cadence.
A new or untrusted command can be skipped by the host, so verify every registration before relying on the cadence.

The hook has these further limitations:

- **Interrupted turns**: An interrupted or failed turn that never emits `Stop` is not counted; the next prompt takes a new baseline.
- **Subagent scope**: A subagent run also captures edits that others make while it runs.
  A subagent working in another directory, such as a separate worktree, is outside its parent's workspace.
- **Unrecorded knowledge**: The hook observes changes to existing project records, so it cannot recover knowledge that was never written down.
- **Unlinked dependencies**: Unchanged documents are found only through Markdown links between selected documents.
  A dependency stated in prose, or a link written as HTML, adds nothing.
- **Native Windows**: Native Windows behavior requires Windows execution checks; the implementation uses platform-specific standard-library locks.

## Diagnostic output

The [manual diagnosis](#inspect-local-observation-state) returns JSON describing the requested settings and local observation state.
On success, it reports [effective include and exclude patterns](#selected-documents), selected paths, and the state location.
It includes no document contents, hashes, prompts, transcript data, or instruction text.

### Status and failure stages

Use `status` to check whether inspection succeeded and `stage` to locate problems with the marker, configuration, or observation state.

| `status` | `stage` | Meaning |
| --- | --- | --- |
| `ok` | Absent | Local inspection succeeded, even if there is no saved state. |
| `not-ascent` | `marker` | The directory has no workspace marker. |
| `error` | `marker` | The marker type is invalid or the marker check failed. |
| `error` | `config` | The configuration at the reported workspace path is invalid or unreadable. |
| `error` | `instruction-file` | The file named by `--instruction-file` cannot be used. |
| `error` | `hooks-file` | The file named by `--hooks-file` or an instruction file it names cannot be used. |
| `error` | `state-location` | The hook could not determine a usable state path. |
| `error` | `snapshot` | The hook could not take a complete document snapshot. |
| `error` | `state` | The hook could not inspect the saved state or prepare the schedules. |
| `error` | `options` | Diagnostic arguments are invalid or could not be parsed. |

An inspection error includes the exception type in `error` and returns exit status 1.
Ordinary event handling retains its fail-open behavior.
A successful inspection does not establish host registration or callback delivery.

### Hook configuration

The `guidance` field lists the [instruction layers](#request-text) in order.
It joins `default`, `workspace`, and `user` with `+` as applicable, for example `default+user`.
With a hooks file, `user` means that at least one hook has an instruction.
The `hooks` object describes each configured hook by name.
Without a hooks file, its only key is `--interval`.

Each hook reports these settings and schedule fields.

| Field | Meaning |
| --- | --- |
| `interval` | Number of changed turns between scheduled boundaries |
| `since` | Count when the hook last came due at a processed `Stop`, or the starting boundary of a new hook |
| `next_boundary` | Count at which the hook is next due |
| `instruction` | Whether the hook has its own instruction |
| `delegate` | Present only when enabled in the current configuration, regardless of whether this hook contributed to the last request |
| `expand` | Mode for adding [unchanged documents](#unchanged-documents) |
| `extra_budget_kib` | Document budget in KiB when the hook adds unchanged documents |

### Pending observations

The shared count and session fields describe saved observations.
Interrupted sessions can leave unhandled snapshots, so the two waiting counts do not measure how many agents are running.

| Field | Meaning |
| --- | --- |
| `changed_turns` | Shared [count of changed turns](#counting-and-requests) |
| `sessions` | Number of saved sessions |
| `awaiting_stop` | Unhandled turn snapshots, including interrupted turns |
| `awaiting_subagent_stop` | Saved [subagent snapshots](#subagent-runs), including runs that never reached `SubagentStop` |
| `pending_paths` | Pending paths across hooks, or for one hook inside its `hooks` entry |

Hooks that add [unchanged documents](#unchanged-documents) also report `deferred` pairs of candidate and source.
The `oversized` list names candidates skipped for at least one source, even if another link fit.

### Last dispatched request

The `last_request` field describes the most recent dispatch, including the paths each hook listed.
A due hook with no paths advances its schedule.
When no hook lists a document, the last dispatched request stays intact.

For hooks adding unchanged documents, the saved request records `links_to`, `context_for`, and the `extra_bytes` charged to each hook's budget.
When individual lists would exceed the [metadata limit](#saved-state), `link_groups` replaces the hook's `links_to` map.
Each group's `documents` share its `links_to` list.
