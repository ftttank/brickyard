The words publish.py (`ab publish`) gives an instance. How this file is written: prompttext.py.

@@ git.timeout
class: interface
watch: [#git]

git {cmd} timed out after {timeout}s

@@ privacy.broken
class: interface
watch: [#privacy_scan]

privacy scan failed, nothing pushed: {err}

@@ privacy.hits
class: interface
watch: [#privacy_scan, brickyard:src/brickyard/daemon/mergequeue.py#push_scan, brickyard:src/brickyard/daemon/mergequeue.py#guard_patterns]

privacy scan ({guard} words, home path, email) found {n} hit(s) (20 at most are listed), nothing pushed:
  {hits}
A new commit that removes them does not clear it: every commit the remote lacks is scanned, and these are already on the base branch. Ask the user: rewrite those commits, or, for a {guard} word that may be public, take it out of `forbid` or add the file to `allow` (that lets through file content only)

@@ changelog.mark
class: interface
watch: [#changelog_mark, #changelog_text, #daily_changelog]

<!-- ab publish adds the newest section below this line -->

@@ changelog.failed
class: interface
watch: [#changelog_section, #changelog_commit]

changelog: {step} failed: {err}

@@ tag.ls-remote-failed
class: interface
watch: [#publish_tag]

git ls-remote {remote} failed: {err}

@@ tag.exists
class:
  - wish: a tag is never moved
  - interface: the rest
watch: [#publish_tag]

{remote} already has tag {tag} ({sha}): a tag is never moved; pick a new name

@@ tag.local-differs
class: interface
watch: [#publish_tag]

a local tag {tag} names {have}, not {remote}/{branch} {rtip}: nothing pushed; pick a new name

@@ tag.what
class: interface
watch: [#publish_tag]

{name} annotated tag {tag} on {remote}/{branch} {rtip} -> {remote}

@@ dry-run
class: interface
watch: [#publish, #publish_tag]

dry run, nothing pushed: would push {what}

@@ pushed
class: interface
watch: [#publish, #publish_tag]

pushed {what}

@@ tag.failed
class: interface
watch: [#publish_tag]

git tag failed, nothing pushed: {err}

@@ tag.push-failed
class: interface
watch: [#publish_tag]

git push of tag {tag} failed (not forced; after a timeout the tag may be on {remote} all the same: `git ls-remote --tags {remote} {tag}` tells; the local tag stays and is reused while the branch tip is the same): {err}

@@ tag.name
class: interface
watch: [#publish, #TAG_NAME]

tag {tag} is not vX.Y.Z (e.g. v0.3.0)

@@ no-item
class: interface
watch: [#publish]

{i}: no such item

@@ not-asked
class:
  - wish: publish only when the user asked for a push on the board
  - interface: the rest
watch: [#publish, #asked_by_user]

{i} was not posted by the user (nor any item up its --parent chain): publish only when the user asked for a push on the board

@@ not-claimed
class: interface
watch: [#publish]

{i} is not claimed by you

@@ not-our-repo
class: interface
watch: [#publish, #change_repos]

{name} is not one of this family's Code repos ({repos})

@@ no-remote
class: interface
watch: [#publish]

{name} has no remote: nothing to publish to

@@ several-remotes
class: interface
watch: [#publish]

{name} has several remotes ({remotes}): pass --remote

@@ no-such-remote
class: interface
watch: [#publish]

{name} has no remote {remote} ({remotes})

@@ not-cloud
class: interface
watch: [#publish, #CLOUD_URL]

{name} remote {remote} is not a cloud URL ({url})

@@ fetch-failed
class: interface
watch: [#publish]

git fetch {remote} failed: {err}

@@ no-default-branch
class: interface
watch: [#publish, #remote_branch]

cannot tell {remote}'s default branch: pass --branch

@@ first-publish
class:
  - wish: the first publish of a branch is the user's, by hand
  - interface: the rest
watch: [#publish]

{remote}/{branch} does not exist: the first publish of a branch is the user's, by hand

@@ no-base
class: interface
watch: [#publish]

no local {base}: {err}

@@ already-at
class: interface
watch: [#publish]

{name}: {remote}/{branch} is already at {base} ({ltip}); nothing to push

@@ already-contains
class: interface
watch: [#publish]

{name}: {remote}/{branch} already contains {base} ({ltip}); nothing to push

@@ diverged
class:
  - wish: publish never forces
  - interface: the rest
watch: [#publish]

{remote}/{branch} ({rtip}) is not an ancestor of {base} ({ltip}): the histories have diverged; publish never forces, nothing pushed. Cooperate on: the merge queue joins them and the push thread then pushes {base}. Off: nothing joins them, and a merge on your own branch does not either (the queue rebases it): ask the user, and say that turning Cooperate on replaces the remote's extra commits with {base}

@@ no-changes
class: interface
watch: [#publish]

no file changes

@@ what
class: interface
watch: [#publish]

{name} {base} {ltip} -> {remote}/{branch} (was {rtip}), its new commits; {stat}; privacy scan clean

@@ what.changelog
class: interface
watch: [#publish, #changelog_commit]

; plus a {changelog} section of {n} line(s)

@@ not-on-base
class: interface
watch: [#publish]

the checkout {repo} is not on {base}, cannot add the {changelog} commit; nothing pushed (or pass --no-changelog)

@@ changelog-not-taken
class: interface
watch: [#publish]

{base} could not take the {changelog} commit ({err}); nothing pushed: run ab publish again

@@ what.commit
class: interface
watch: [#publish]

 (commit {sha} on {base})

@@ push-failed
class: interface
watch: [#publish, #git]

git push failed (not forced; if it timed out, {remote} may have it all the same: run ab publish again, it says so then): {err}

@@ help
class:
  - wish: only for an item the user posted asking for it (never forced)
  - habit: never close it as "someone pushes later" without it
  - interface: the rest
watch: [#add_parser, #publish]

R1464: push a Code repo's merged base to its cloud remote, only for an item the user posted asking for it (never forced; the push thread's push_guard scan; `ab publish <repo> --item <id> [--dry-run]`). The commit still only on your branch? `ab done <id> --after-merge "ab publish <repo> --item <id>"`: the board posts that step as a new card under it once your branch merges (R8198); never close it as "someone pushes later" without it (R6469)

@@ help.repo
class: interface
watch: [#add_parser]

folder name of one of the family's Code repos (e.g. brickyard)

@@ help.item
class: interface
watch: [#add_parser, #publish, #asked_by_user]

the card you hold now: the user's own that asks for the push, or one under it (an --after-merge card: its own id, not the closed card's)

@@ help.remote
class: interface
watch: [#add_parser]

default: origin, or the only remote

@@ help.branch
class: interface
watch: [#add_parser]

the remote branch; default: the remote's default branch

@@ help.dry-run
class: interface
watch: [#add_parser]

everything but the push

@@ help.no-changelog
class: interface
watch: [#add_parser]

do not add this upload's section to {changelog} (added by default when the repo has one)

@@ help.tag
class:
  - wish: a tag the user asked for on the board
  - interface: the rest
watch: [#add_parser, #publish_tag]

R15903: push one annotated tag on the remote branch tip instead of the branch (a tag the user asked for on the board; a name the remote has is refused; no Release, no version bump)
