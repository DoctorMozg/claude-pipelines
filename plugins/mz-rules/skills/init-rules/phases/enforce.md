# Settings Enforcement

Claude Code applies permission settings and hooks. Repository rules guide the model, and project-controlled CI enforces required integration and delivery checks.

## Managed settings

Propose these entries at the approval gate in `phases/run.md`. Keep an existing attribution value and leave unrelated permissions and settings alone.

```json
{
  "attribution": {
    "commit": "",
    "pr": ""
  },
  "permissions": {
    "ask": [
      "Bash(git push *)"
    ],
    "deny": [
      "Read(./.env)",
      "Read(./.env.*)"
    ]
  }
}
```

Earlier versions installed this whole-tree pre-commit hook. It can run fixers on the user's unrelated edits. On an approved install, re-run, or uninstall, remove the exact hook object from an unscoped `Stop` group. A group with a matcher or other keys is customized. Preserve that group, any changed hook object, and any other hooks in the same group.

```json
{
  "type": "command",
  "shell": "bash",
  "timeout": 300,
  "command": "cd \"${CLAUDE_PROJECT_DIR:-.}\" || exit 0; [ -f .pre-commit-config.yaml ] && command -v pre-commit >/dev/null 2>&1 || exit 0; grep -q '\"stop_hook_active\": *true' && exit 0; { git diff -z --name-only --diff-filter=d HEAD; git ls-files -z --others --exclude-standard; } 2>/dev/null | xargs -0 -r pre-commit run --files 1>&2 || exit 2"
}
```

Explain these limits with the proposed settings:

- Claude Code matches the permission entries against the command and tool input. They help prevent accidental pushes and reads.
- Run the project's configured fast, deterministic local checks on paths changed for the task. Use a configured check-only command or an isolated checkout when automated fixers could touch user edits. Keep slow, cross-project, or environment-dependent checks in project-controlled CI. For a required delivery check, verify the expected job actually ran on the revision being accepted.

## Step 1: Plan settings changes

1. Resolve the settings path. Project scope uses `.claude/settings.local.json` at the Git root or, outside Git, in the working directory. Global scope uses `<CONFIG_DIR>/settings.json`.
1. If `command -v jq` fails, report that settings were skipped and include the managed settings fragment in the final report. Report legacy hook retirement as unverified. Stop the settings step here.
1. If the file exists, require a single JSON object using `jq -es 'if length == 1 and (.[0] | type) == "object" then true else error("expected one settings object") end' "<file>"`. On an error, ask with the path and jq's message before writing.
1. Install or re-run: mark each managed setting `add` or `already present` and each exact legacy hook match `remove`. Keep attribution when the key already exists with any value.
1. Uninstall: mark present managed settings and legacy hooks `remove` only when they exactly match the shipped entries.
1. In project scope, if adding a new settings file inside Git and `git check-ignore -q .claude/settings.local.json` fails, propose adding that path to `$(git rev-parse --git-path info/exclude)`. Step 7f of `phases/run.md` applies the approved exclude.

## Step 2: Apply approved settings changes

Skip this step when the plan has no approved settings changes. In `<PROJECT_ROOT>/.mz/task/<task_name>/settings_fragment.json`, write an object using only the keys the plan needs:

- `add` is a managed settings fragment for approved entries to add.
- `remove` is a managed settings fragment for approved entries to uninstall.
- `legacy_stop_hook` holds the exact shipped hook object when retirement was approved.

Use the Write tool for this fragment so the retired command is treated as JSON data. Apply the plan in a single jq operation:

```bash
F="<settings file>"
FRAG="<PROJECT_ROOT>/.mz/task/<task_name>/settings_fragment.json"
mkdir -p "$(dirname "$F")"
{ if [ -e "$F" ]; then cat -- "$F"; else printf '%s\n' '{}'; fi; } | jq -es --slurpfile plan "$FRAG" '
  if length == 1 and (.[0] | type) == "object" then .[0] else error("expected one settings object") end
  | $plan[0] as $p
  | if (($p.remove // {}) | has("attribution")) and .attribution == $p.remove.attribution then del(.attribution)
    elif (($p.add // {}) | has("attribution")) and (has("attribution") | not) then .attribution = $p.add.attribution
    else . end
  | reduce ("ask", "deny") as $k (.;
      ($p.remove.permissions[$k] // []) as $old
      | ($p.add.permissions[$k] // []) as $new
      | (.permissions[$k] // []) as $current
      | ($current - $old) as $remaining
      | ($remaining + ($new - $remaining)) as $values
      | if $values == $current then .
        elif ($values | length) > 0 then .permissions[$k] = $values
        else del(.permissions[$k]) | if .permissions == {} then del(.permissions) else . end
        end)
  | if $p.legacy_stop_hook and
       any(.hooks.Stop[]?; keys == ["hooks"] and any(.hooks[]?; . == $p.legacy_stop_hook))
    then .hooks.Stop |= map(
      if keys == ["hooks"] and any(.hooks[]?; . == $p.legacy_stop_hook)
      then .hooks |= map(select(. != $p.legacy_stop_hook)) | select(.hooks | length > 0)
      else . end)
      | if .hooks.Stop == [] then del(.hooks.Stop) else . end
      | if .hooks == {} then del(.hooks) else . end
    else . end
' > "$F.tmp" && mv "$F.tmp" "$F" || { rm -f "$F.tmp"; echo "settings update failed" >&2; exit 1; }
```

Keep the settings file even if it contains only `{}`. Record additions and removals in `state.md` under `SettingsAdded` and `SettingsRemoved`.

## Verification

- Verify the updated file is a single JSON object. Use `jq -e` to confirm each recorded addition exists and each recorded removal is absent. For legacy hook removal, use the same object and unscoped-group match as Step 2.
- If the operation fails, the original settings file stays in place. Report the jq error and mark the settings step failed in the Step 8 report of `phases/run.md`.
