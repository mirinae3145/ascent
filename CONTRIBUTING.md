# Contributing

This guide states the requirements for changes to Ascent.
It covers the scope and placement of content, the hook's constraints, the checks to run, and the Markdown and licensing procedures.

## Scope and placement

- Keep Ascent's reusable workspace concepts independent of personal instruction hierarchies, machine paths, installation managers, and domain-specific research or development policies.
- Keep the canonical workflow in `skills/ascent/SKILL.md` and optional hook mechanics in its linked hook guide.
- Keep the skill self-contained when installed independently of this repository.
- Keep generated indexes, caches, runtime state, and installation-specific records out of tracked source.

## Hook constraints

- The hook only observes bounded, selected project documents and returns host-compatible continuation requests.
- The hook must not write workspace documents, follow target links, call a model service, modify trust settings, or infer task completion from an event.
- Changes to counters and pending file sets must remain safe under concurrent sessions and repeated events.
- Requesting refinement must remain distinct from verifying that it was performed.

## Checks

- **Behavior**: Run the behavioral checks from the repository root.

  ```bash
  python3 -m unittest discover -s tests -v
  ```

- **Skill changes**: When changing the skill, also run the available skill validator.
- **Hook tests**: Test both supported event payloads and failure behavior.
  Non-Ascent directories, malformed input, unsupported events, subagent events, and read-only plan mode must not produce continuation requests.
- **Windows**: When native Windows checks are available, run them before claiming Windows execution was verified.

## Markdown

For Markdown changes, take these steps with an installed copy or a checkout of the [mddt](https://github.com/mirinae3145/mddt) skill:

1. Start from the skill's [entry](https://github.com/mirinae3145/mddt/blob/main/skills/mddt/SKILL.md) and follow its [writing procedure](https://github.com/mirinae3145/mddt/blob/main/skills/mddt/references/writing.md).
1. Place content in the document tree before writing it.
1. Once the content settles, reread each changed topic whole.
1. Run the checker as `uv run <mddt-skill-dir>/scripts/mddt.py .` from the repository root.
   It covers only the requirements a parser can decide.

To find or verify information in these documents, follow the skill's [reading procedure](https://github.com/mirinae3145/mddt/blob/main/skills/mddt/references/reading.md).

## Licensing

Keep every tracked file covered by an annotation in [`REUSE.toml`](REUSE.toml).
Use the SPDX license identifier for each kind of file.

| Files | SPDX license identifier |
| --- | --- |
| Scripts and tests | `MIT` |
| Documentation | `CC-BY-4.0` |
| Repository configuration | `CC0-1.0` |

Place a new file under a covered path, or add it to the matching annotation.
Running `uvx reuse@6.3.0 lint` from the [REUSE tool](https://reuse.software/) confirms that every file is covered.
