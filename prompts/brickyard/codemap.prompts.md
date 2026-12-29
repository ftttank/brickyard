The words codemap.py gives an instance (`ab code map`). How this file is written: prompttext.py.

@@ unknown-repo
class: interface
watch: [#_split_target]

unknown repo '{repo}'. Known: {known}

@@ none
class: interface
watch: [#_split_target]

(none)

@@ no-repos
class: interface
watch: [#render, #repo_map, #resolve_plan_dir, brickyard:src/brickyard/knowledge.py#repos]

ab code map: no code repos (policy.json `code_repos`/`worktrees`, or AB_WORKTREE with AB_WORKTREE_REPO); pass --plan-dir <plan folder> or set AB_PLAN_DIR (the current folder is not looked at).

@@ name-a-repo
class: interface
watch: [#render, #_default_repo]

ab code map: name a repo: {repos} (e.g. `ab code map {first}`).

@@ no-default-repo
class: interface
watch: [#render, #_default_repo]

ab code map: no default repo for path "{target}"; prefix it with a repo: {repos}.

@@ missing
class: interface
watch: [#render]

ab code map: {repo}:{rel} does not exist under {root}

@@ no-match
class: interface
watch: [#render]

ab code map: nothing matched {what}

@@ help
class: interface
watch: [#main]

Live code map (ab code map).

@@ help.map
class: interface
watch: [#main]

print a generated map of the code

@@ help.target
class: interface
watch: [#main, #render, #_split_target, #_default_repo]

<repo>:<path|dir>, a repo name, or a path in the default repo (your worktree's, else the only one). No target or a bare repo name: its src/ only, when it has one; <repo>:. is the whole repo

@@ help.grep
class: interface
watch: [#main, #_render_file]

keep only files whose path or description, and top-level symbols whose name or description, contain this word (not the code text); shows those symbols

@@ help.plan-dir
class: interface
watch: [#main, #resolve_plan_dir]

the plan family dir (default: AB_PLAN_DIR, else AB_FAMILY_DIR, else the folder the AB_BOARD board is in)
