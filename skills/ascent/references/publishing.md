# Publish Git workspace records

The [publisher](../scripts/publish.py) previews outgoing commits, publishes an authorized revision, and runs the workspace's checks in CI.
Run it from the marked root of a Git worktree.
Use the workspace's contributor contract to find its destination, publication points, review route, and required approvals.

## Configure the workspace

Commit the settings through the workspace's review route before using the publisher.
The tracked `.ascent.toml` supplies two inputs for direct publication.

- **Eligible paths** use workspace-relative patterns with `/` separators.
  A single `*` matches within one segment and `**` matches zero or more segments.
  Direct publication requires a nonempty allowance.
  Changes to the marker itself go through review, even if a pattern covers it.
- **Repository checks** run as a command and separate arguments from the workspace root without shell expansion.
  Put all checks required for publication in this entry point, including any comparison with an external original that the repository maintains.
  Configure CI to run the publisher's `check` action on the checked-out revision.

For example, this workspace allows direct publication of records and decisions.

```toml
[publish]
allow = ["records/**", "decisions/**"]
check = ["python3", "tools/check_all.py"]
```

## Preview and publish

The same requirements apply to both preview and push.

- **Concurrent writers**: Give each concurrent writer its own worktree and commit the intended changes there.
- **Checkout**: Use a complete checkout with every tracked file present and no index entries marked `skip-worktree` or `assume-unchanged`.
- **Local changes**: Keep the index and worktree clean, with no untracked files except those Git ignores.
- **Script and destination**: Use the installed script path and the destination named by the contract.

Use the preview to obtain approval for the exact range you will push.

1. Run `python3 /path/to/ascent/scripts/publish.py preview origin main` to inspect the proposed publication.
   The preview fetches the named remote's single push destination and prints its branch tip and the local head as `BASE -> HEAD`.
   It lists the outgoing commits and their touched paths.
   It checks each commit against its parents, including deletions, both names of a rename and changes that later commits undo.
   If histories have diverged, integrate the fetched revision according to the workspace contract and preview again.
1. After approval, run `python3 /path/to/ascent/scripts/publish.py push origin main BASE HEAD` with both full commit IDs from the approved preview.
   If either revision has moved, preview the new range and obtain approval again.
   The publisher verifies the range, runs the configured check, and verifies the worktree is still clean at the checked revision.
   It advances the destination from the fetched revision to that exact descendant.
   If the check fails or another writer moves the destination, inspect the result and retry with the current history.

In CI, run `python3 /path/to/ascent/scripts/publish.py check` from a complete checkout of the revision.
This action reads the committed check command and returns failure if it fails, without contacting a remote.

## Refinement across sessions

The [document hook](hooks.md) tracks records within each worktree and shares the pending paths among sessions using that directory.
An integration during an observed turn can add changed records to the receiving worktree's queue.
An integration completed before the first snapshot forms part of the baseline.
The workspace can exclude generated documents from refinement while still allowing publication of those documents.
