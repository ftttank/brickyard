# Changelog
Uploads to GitHub `main`, newest first, starting at the second upload (GitHub `49e2e0d`, 2026-11-22).
There are no version tags yet; each section is keyed by the GitHub range it covers.

From the upload after `beb420f` on, `ab publish` writes each section itself and uploads it with the code: one
line per commit, its subject (the end state of that change) and its short sha. The sections up to `beb420f`
were written by hand and summarise each change's end state. Up to `4a135ce` (2026-11-23), GitHub got one
snapshot commit per upload; since then every local commit goes up as it is, so `git log <a>..<b>` lists the
commits behind a section.

<!-- ab publish adds the newest section below this line -->

### 2026-12-22 (GitHub `3627a65` → `7a872c4`; 11 commits, 22 files, +1061 / −617 lines)
- a run copy on a detached HEAD is reported as 'detached' (release.why.detached shown), not skipped (`3a6ec0c1`)
- Cleanup deletes a leftover worktree folder git no longer lists, with its branch (R18386-3) (`ed6e1532`)
- test_operator's kept-worktree fixture has the .git file a live worktree has (not a R18386-3 shell) (`42137abd`)
- never give up on an in-use worktree; keep it while the instance's kept processes run (`e68e1c70`)
- mark the hold_for_kept log reason not-prompt (the log reads it) (`4689e14c`)
- sessions column marks an answer late only if it came after the asker's last turn ended and it is not busy in the background (R18552-2) (`fe806fcb`)
- knowstale marks an entry stale when an audit finding names it (R18357-2) (`69918080`)
- basis field: an overturned conclusion's other copies in the plan's notes are fixed and named in changes (`1574e566`)
- write rule: build output and caches only in own worktree or _scratch (R18389-4) (`fabe2343`)
- knowledge review checks numbers/conclusions against the cited result and other entries on the same quantity, not only code (`7408e38d`)
- Cooperate shows one Devices list (yours marked full access, members marked member with their switches) (`7a872c47`)

### 2026-12-18 (GitHub `56dcd53` → `9a89f49`; 15 commits, 216 files, +73298 / −23546 lines)
- the knowledge check's skip key names the check code that ran, so a restarted daemon makes its first pass even when the old process had already passed on the new commit (`dcee3f5e`)
- the review of the checklist field's words also watches the code that defines and inherits a to-do's cause (`cb8addab`)
- --confirm is described for any card that does a plan item, not only one posted for it; the review card says how to look up changes when the recorded check is a date or a cut commit id (`7d3e98fa`)
- an answer without Allow changes sends the change to the result's checklist, not to a new question; the rotate message says what a successor reads; the knowledge rule says a commit marks an entry only when it touches a name the entry mentions (`a0f4e07f`)
- README: executor split from the daemon in text and Fig. 2, dated 2026-12-17 measured numbers, new Fig. 4 (`f2b5479b`)
- the modify guard's two refusals send a proposed change to the result's checklist with its root cause, not to explain or a question to the user (`66922a1b`)
- no text for an instance is taken at import any more: constants made of TEXT(...) or of a rule are functions or read where they are used, and a test refuses a new one (`43222b2e`)
- the prompts are apart from the program, in prompts/, and are read live from a prompt pack: made and checked as a merge lands, put in place whole, each text in the versions older programs can use; a change of words alone restarts nothing (`f2d79e56`)
- python -m brickyard.promptpack says which prompts a copy reads (`7b00c9e2`)
- a member's executor holds one call on the host and is woken by a changed card or program, its own turn ends and due moments; the 15 s tick (--every) and the 30 s version check (poll_s) are gone (`f8db0b9d`)
- a member's machine takes the new prompt pack the moment the host names new code, cards in hand or not; its program moves when idle, and a commit of words alone restarts nothing there (`6895a6bc`)
- a real-process test's teardown ends a process only while its pid is still the recorded one, and a test's ab that ends without a word names its exit code (`111c6aa6`)
- run-copy notice says the fix per status; a failed prompt pack points at prompts/ (`6431b8a4`)
- release.behind.body drops the version line (empty old/'?' new without a run copy) (`27c1c877`)
- release.why.error names the run-copy move, not only the fast-forward (`9a89f49d`)

### 2026-12-17 (GitHub `63dc2dd` → `ccb33a7`; 134 commits, 285 files, +14739 / −4341 lines)
- the phone shell Android and iOS share: manifest and icons (add to home screen, full screen), register hints per system, Back closes a drawer, launch on the last family, an out-of-reach page (service worker, phones only) (R16058-1) (`7a3725ba`)
- the console on a phone: no sideways scroll, Tasks and Alerts & sessions as two panes, finger-size controls, Enter is a new line on a touch screen, the send button stays above the keyboard (R16618-2) (`ced922d6`)
- the hand-over of this computer's token reads off a request body before it replies and closes, so a client that sends one always gets its reply (WinError 10053) (`919f8a9f`)
- the narrow layout keeps the header, what scrolls under it and the toast clear of the notch and the home bar (the phone shell and the narrow layout merged) (`6bb5f133`)
- a card without commits of its own on a plan's branch hands in a merge record (the plan card, a restart wait, an --after-merge step), so the plan's landing gives it the commit it went live as (`3c9b7da9`)
- gateway backend option probe: a backend waiting for a person is given up on after its timeout, with a hint (`38dacf59`)
- list the gateway probe's error text in the prompt index (an instance reads it) (`7da7b881`)
- each to-do of a Plan card's checklist names the files it changes; two that share one are refused (one to-do, changed and tested once), and its card takes them as its touches (R17100-6) (`388b2633`)
- gateway probe waits for its kill to finish before failing the call, so the next call never reuses the dying backend; the test waits for the killed processes to go (`3f2cb965`)
- the start rule for an unauthorized card no longer says to pass --qa (accepted, read by nothing) (`a5737e4d`)
- the refused-step rule fires on the git command it is about, two rule texts corrected (`9c59adcd`)
- rules say their class (interface / wish / habit); a model not seen before calls up the review by class (`12b1fcef`)
- no vendor's model names in the core's text (`c3b4b9e7`)
- the words of a program file are in a text file next to it (prompttext.py); causegate.py moved first, each move compared with the version before for every value and condition (`761441cb`)
- the move check reads text put together with % (the gateway's); the gateway finds the brickyard package from its place in the repository, also under python -I (`733e27af`)
- the words runtime_acp.py gives an instance are in runtime_acp.prompts.md (`381c7b5a`)
- the words runtime_codex.py gives an instance are in runtime_codex.prompts.md (`71b35e2e`)
- the words runtime_claude.py gives an instance are in runtime_claude.prompts.md (`c099d09d`)
- the words file_knowledge.py gives an instance are in file_knowledge.prompts.md (`4ea52013`)
- the words plan_write_guard.py gives an instance are in plan_write_guard.prompts.md (`fd6200c9`)
- the words mcp_gateway.py gives a session are in mcp_gateway.prompts.md (`5c9edb51`)
- plan_write_guard still refuses when its text file cannot be read; the gateway's tests start it with -I, as instances do (`e3d95196`)
- shell_words puts a text file's words into a hook script as words, never as a command (`251ea6df`)
- membertext.py's words are in membertext.prompts.md (`60a66f3d`)
- modifyguard.py's words are in modifyguard.prompts.md (`fb87a97c`)
- remote.py's words are in remote.prompts.md (`ae35f3ff`)
- memberwork.py's words are in memberwork.prompts.md (`df368a25`)
- the words of gitserve.py's pre-receive hook are in gitserve.prompts.md (`467fb0e5`)
- the words of memberhome.py's pre-push hook are in memberhome.prompts.md (`3ff028dd`)
- tests compare both hook scripts on disk byte for byte (`26f567f3`)
- board_repair.py: its words for an instance moved to board_repair.prompts.md, unchanged (`a2e804bf`)
- board_base.py: its words for an instance moved to board_base.prompts.md, unchanged (`6e94ed9e`)
- board_cycle.py: its words for an instance moved to board_cycle.prompts.md, unchanged (`079fca52`)
- board_overlap.py: its words for an instance moved to board_overlap.prompts.md, unchanged (`44e41352`)
- boardclient.py: its words for an instance moved to boardclient.prompts.md, unchanged (`a188f27a`)
- board_text.py: its words for an instance moved to board_text.prompts.md, unchanged (`d407425b`)
- board_waits.py: its words for an instance moved to board_waits.prompts.md, unchanged (`2be7208c`)
- board.py: its words for an instance moved to board.prompts.md, unchanged (`66a4937d`)
- thread_context.py: the words for an instance are in its text file, word for word (`c5375966`)
- userprefs.py: the words for an instance are in its text file, word for word (`2077582e`)
- turnaudit.py: the words for an instance are in its text file, word for word (`ab0d5a13`)
- ui/actions.py: the words for an instance are in its text file, word for word (`08b6278e`)
- result_schema.py: the words for an instance are in its text file, word for word (`41aa11e6`)
- result_schema.json: the result fields' words are in result_schema.prompts.md, schema() puts them back, equal to the file before (`e77a9681`)
- the words of plan.py are in plan.prompts.md, unchanged (`e09ef610`)
- the words of planinit.py are in planinit.prompts.md, unchanged (`9fe39643`)
- the words of precheck.py are in precheck.prompts.md, unchanged (`b191b137`)
- the words of procs.py are in procs.prompts.md, unchanged (`a38ec7e0`)
- the words of publish.py are in publish.prompts.md, unchanged (`8b8b3496`)
- the words of famcount.py are in famcount.prompts.md, unchanged (`025710e7`)
- the words of gittrack.py are in gittrack.prompts.md, unchanged (`b35f27d7`)
- the words of guardrails.py are in guardrails.prompts.md, unchanged (`126e9add`)
- the words of testlimit.py are in testlimit.prompts.md, unchanged (`4f690052`)
- the words of knowaudit.py are in knowaudit.prompts.md, unchanged (`a3e58d64`)
- the words of knowcheck.py are in knowcheck.prompts.md, unchanged (`95f0a81c`)
- the words of knowhints.py are in knowhints.prompts.md, unchanged (`a7406ae5`)
- the words of view.py are in view.prompts.md, unchanged (`2d3b80b8`)
- the words of itemview.py are in itemview.prompts.md, unchanged (`dd831f50`)
- the words of inbox.py are in inbox.prompts.md, unchanged (`d4df6b7b`)
- the words of codemap.py are in codemap.prompts.md, unchanged (`a9eaa94e`)
- the words of hostrun.py are in hostrun.prompts.md, unchanged (`5bc2b273`)
- the words of handoff.py are in handoff.prompts.md, unchanged (`bffe1ea3`)
- the words of cli.py are in cli.prompts.md, unchanged (`250b3a7e`)
- promptclass.py's words moved to promptclass.prompts.md, word for word (`8180dad7`)
- promptscope.py's words moved to promptscope.prompts.md, word for word (`9adfc81e`)
- actionrules/__init__.py's words moved to actionrules/__init__.prompts.md, word for word (`e746796a`)
- control/dashboard.py's words moved to dashboard.prompts.md, word for word (`e8452e23`)
- control/goalcheck.py's words moved to goalcheck.prompts.md, word for word (`9594d364`)
- control/knowstale.py's words moved to knowstale.prompts.md, word for word (`b44da438`)
- control/memreview.py's words moved to memreview.prompts.md, word for word (`e4e86e7a`)
- control/planschema.py's words moved to planschema.prompts.md, word for word (`ff2413b8`)
- control/reconcile.py's words moved to reconcile.prompts.md, word for word (`14a9c873`)
- control/spec.py's words moved to spec.prompts.md, word for word (`53d42926`)
- control/planstate.py's words moved to planstate.prompts.md, word for word (`dfa7ae2e`)
- control/planupkeep.py's words moved to planupkeep.prompts.md, word for word (`79e3d471`)
- control/spechook.py's words moved to spechook.prompts.md, word for word (`e97f85da`)
- control/status.py's words moved to status.prompts.md, word for word (`26e82eea`)
- the words of daemon/briefs.py are in its text file (`ab79185f`)
- the words of daemon/core_cloud.py are in its text file (`cd26cdae`)
- the words of daemon/core_executor.py are in its text file (`28594991`)
- the words of daemon/core_handover.py are in its text file (`9af79c34`)
- the words of daemon/core_lib.py are in its text file (`80e575d3`)
- the words of daemon/core_merges.py are in its text file (`3d90eb25`)
- the words of daemon/core_plans.py are in its text file (`2f0d72d3`)
- the words of daemon/core_lifecycle.py are in its text file (`e778ee48`)
- the words of daemon/core_starts.py are in its text file (`1e4a9884`)
- the words of daemon/core_waits.py are in its text file (`145c4bea`)
- the words of daemon/core_wakes.py are in its text file (`fd4a7f4a`)
- the words of daemon/deniedskill.py are in its text file (`d3f17108`)
- the words of daemon/knowtrees.py are in its text file (`c7d840da`)
- the words of daemon/mergequeue.py are in its text file (`6ef96d0b`)
- the words of daemon/policy.py are in its text file (`dd004cca`)
- the old prompt index and the words-only check go; a test keeps every text for an instance out of the program; modify: prompts opens text files, shared rules and tests only (`8a0b1d3a`)
- the last phrases an instance reads are in text files: short refusals, the test queue's lines, the board service's and the gateway's errors, word for word (`957f8888`)
- the review card, the start rule and the docs tell of the text files, not of the index that is gone (`832c1eca`)
- the class line of the unauthorized-card rule no longer names --qa, which its text dropped (R17376) (`0bc91fd8`)
- the denied skill the daemon writes names its wish, habit and interface parts, and adding a kind keeps a family's own class lines (`491e7718`)
- the review card and the repeat-question refusal drop clauses that repeat the brief or the sentence before (`c6c86903`)
- the handed-on answer and the not-restarted note drop words that repeat or contradict the text given with them (`d3a613cc`)
- a recheck whose expected part has no number is refused at the hand-in (R17583 A) (`9573e981`)
- the refused-step rule fires on rm -r run as a command, not as a search word; root-cause says the same in fewer words (`59d6f3a3`)
- the member-text head and the nearest-entries line drop clauses that repeat the same text or the brief (`bf180c47`)
- the Audit playbook names expert's one paid call (the pre-screen) instead of saying there is none; a typo in the knowledge rule (`12656ac5`)
- the memory review's text no longer points to text that is not on the card, and says plainly that rule use is not recorded (`181e1705`)
- the executor's note and the own-words reply hint say the same in fewer words (`52881f9b`)
- three program prompts say the same in fewer words; the cause gate's refusal no longer repeats the root-cause rule shown with it (`6f378218`)
- the basis line asks for the record read now; a refused basis is told how to shorten it (`1c82d5fb`)
- recheck.how.no-figures no longer repeats what recheck.body says about a number that cannot be measured (`63a4fcba`)
- three refusal texts of cli.prompts.md say what their checks accept (prompts-only put-back, done.tests-failed, done.unnamed-entries) (`afaa9ca4`)
- done.unnamed-entries asks for each name as it is written in the message (`ff651f31`)
- the merge card's test advice no longer says the failed tests are recorded in the worktree (not so on a plan's repair card) (`a783059b`)
- the failing-test refusal says to name the test in changes, not explain (explain refuses test names); no capitals in the several-plans note (`f3f4df1c`)
- the no-repos message of ab code map names code_repos, the key the repo map reads, not repos (`1da51465`)
- the modify: discuss line says the same in fewer words, without 'on purpose' (`a0be9dd8`)
- the plan-check note and three refusals drop words that the field's own text, printed with them, already says (`56b83a73`)
- the models in use count the runs from before the cards named their model (2026-12-12), read once from the saved turn results (`4caff644`)
- after the first pass a model only the saved turn results name is taken as gone through: listed as in use, it calls up no review (R17735) (`44adf445`)
- the first refusal of ab done for a forbidden word also says to rewrite those commits (`a68456ec`)
- the commit check on Goal / Direction / Workloads is installed by the program in every family (R17650) (`2f892e65`)
- the knowledge usage count takes an entry opened in any knowledge folder of the plan (plan folder, knowledge repository, any card's checkout), and counts cached by the older parse are redone (`0ff70be2`)
- known.git-merge lets a knowledge card's merge card/<id> through; member-conflict is settled in the instance's own knowledge worktree (R17590) (`3963820e`)
- member-conflict's watch names no vendor path (test_core_has_no_vendor_names) (`05bbf445`)
- the item-language preference says it without the Chinese example, in the words of the fixed-language one (`ffcd18a7`)
- the brief test looks for the item-language wish by its meaning words, not the dropped Chinese example (`6b9f7bb3`)
- what a card waits for and its recheck are told apart once, where the wait is read; a plan no longer waits for a count that starts only when it is live (`e66d5a82`)
- the modify guard hook judges git commands by the repo they act on; the per-repo deny rules, which Claude Code copied into every instance's context, are gone (`350babc8`)
- every daemon start installs the plan commit check, a restart on new code included (`4315e4d6`)
- two outdated prompt sentences: the denied skill is committed to the knowledge repository; plan archive checks only the format of knowledge/ entries, not a size (`96c62e85`)
- an instance whose own background command still runs (a queued ab done) is not rotated; rotations asks the runtime at that moment, and the end of a turn the agent ran by itself wakes the daemon (`d055f188`)
- the two recheck-deadline refusals watch plan_rechecks, which acts on that deadline, not resolve_expired_waits (`fed69c6a`)
- the Audit playbook no longer asks for a topic: expert's command takes the claims from the project itself and ignores --topic; a sub-module is audited by giving its folder as --project (`2b4b04be`)
- knowledge headers lose evidence: and as_of:; who changed an entry and its last check are read from git (knowlog), a stamp is a commit of its own, reconcile moves old headers of every family into git, a card's old-header branch lands without conflicting on them (`0a1211b7`)
- an unauthorized card proposes a change only as a checklist, each to-do with its root cause (ab rules checklist prints the form); the authorized card that does the one to-do left itself inherits its cause and runs the repro first (`38859f21`)
- a member is one device: requests ask only for the device's name, a name in use or once in use gets a number, the Members list has a line, switches and Revoke per device; the owner's devices of every board here are listed (`ccb33a77`)

### 2026-12-16 (GitHub `b0af425` → `388bbce`; 48 commits, 168 files, +11026 / −1918 lines)
- daemon instances are live by registry record and supervisor process, not status report time (`ed38b4e0`)
- judge rung-and-not-woken from ring / wake records, not from idle sleep length (`f9d828b1`)
- a closed wake Listener writes no wake record and no port file (add racing close) (`86a0a27e`)
- judge a daemon running by its run.lock, not by how long since its last tick (`e32ccb4f`)
- a failed-merge card whose repair cherry-picked it into its own worktree (no merge record of its own) is marked merged, landed as the commit that repair instance's train landed; its restart wait is judged by that commit; the conflict card says the original's wait needs no re-pointing (`f01b71a2`)
- empty Quote with Plan sends 'go with your recommendation' (PLAN_TEXT); Default still refuses (`e63c8676`)
- plan branches (off by default): a plan's cards start from and land in plan/<plan card> (`e2a05590`)
- watchdog judges an idle daemon stuck by rung-and-not-woken (wakeup.unanswered), not 30m past its wake time (`a34eae12`)
- tests count only daemon header lines (slow-tick lines also start with 'daemon: '), and fields-file card() asserts its claim succeeded (`c0834137`)
- console shows what a plan waits on; a card merged into its plan's branch reads as not live (`f9d53474`)
- time the parts of gate_waits and orphan_replies (`5cdc873e`)
- a finished plan's branch goes into base as a whole; plan_branches on by default (`711a4388`)
- a recheck card that finds its target missed asks the user first, whatever the round (`d94fe63e`)
- a member's cards follow plan branches too: the claim makes plan/<P>, the host's git service shows it, the executor starts the card from origin/plan/<P>, the hand-in lands in it (`07e4bc80`)
- a member's repair card of a plan's landing works on base, as a host worker's (plans.card_plan shared); the plan_branches-off tests switch it off themselves (`0d888aa0`)
- a repair card is tagged with the card it repairs and shares its merge record; the rules that inferred a landing from the repair card are gone (`aae85363`)
- the repair card of a plan's landing hands in its whole branch, so its own merge record says when the plan landed (tag carries; _fix_unmerged and the use of the deleted repair_landed are gone) (`62e77b05`)
- a Plan card's checklist is a tree: the user's acceptance and limits (decided words or an open question), to-dos under them; new to-dos refused while a question is open; a posted to-do card carries its acceptance; Plan rule asks about the frame first (R16381-1, R16355-1) (`25b248ea`)
- the card that carries out a plan closes only with every acceptance and limit of its checklist checked (met / unverified, with evidence; unmet goes on as a card under it), shown open in the console (R16500-1) (`913ce84f`)
- a member's card hangs only under that member's own cards (R16088-1) (`e4792701`)
- what a member wrote is marked as theirs (material, no instruction) wherever an owner's instance reads it (R16088-2) (`dc045102`)
- cards that change the same file are merged only within one plan; of different plans the later one waits (--after), and a wait on another plan's card counts as a wait on that whole plan in the cycle check (R16623-4) (`8447fa86`)
- one authorization is split into several plan cards when the limits want separate releases: the split note, the hint of ab post and the Plan rule say so; a split-off plan card does only its own to-dos (R16623-2) (`ce40787b`)
- a wait on a plan's card from outside that plan (--after, after:, child:, children) holds until the plan is in base, a cycle through a plan's landing is refused (R16623-3) (`b0c73b7f`)
- a test walks one authorization through three plans that go live separately (R16623-1) (`a964f79f`)
- ab done's auto-commit asks what is staged, not git status, whether there is anything to commit (a rewrite with other line ends is nothing) (`89c9c927`)
- a token per person and device, with a role, an idle expiry (90 days, moved on by use) and its own revoke; members.identify is the one lookup, old members.json rows keep working (R16068-1) (`0af96bd3`)
- the https:443 entry has three states (public, tailnet only, off) and a My devices switch in settings opens it to the owner's tailnet while Cooperate is off (R16611-15) (`0a011802`)
- register a device from its own browser: no code over the tailnet, the owner picks own device / member, devices listed by person with their own revoke (R16611-13) (`30f85af0`)
- two switches per member, off by default: run by this computer (their new cards are worked here by an instance that holds only their rights on the board) and may contribute code (Allow changes, hand-ins, merges; R16102-1, R16155-1) (`ef7e05d6`)
- the Allow changes switch decides by itself whether a member is offered it; a page test renders the box for a member with and without it (`d785d0aa`)
- the console and the board service go by the token only: an owner's other device is the owner, what is for the computer alone is refused to it (403), an owner's token works at the computer and inside the tailnet only; a page opened at the computer gets its token by itself and one left open over the upgrade reloads itself (R16611-14) (`b38689ce`)
- docs, the VS Code extension's and the benchmark's calls with this computer's token (R16611-14) (`f20ae2b9`)
- a member's executor works with a machine token of its own, only for its member's cards; the device's token no longer claims, hands in or pushes; several executors of one member keep apart; an old executor updates itself and swaps its token (R16063-1) (`8fa737e6`)
- the executor outlives a reader of its status.json (Windows refused the replace) (`58feda13`)
- an executor meets only its own machine's process and restart waits (`e4f95b6f`)
- the board service parses each log line once, replays an unchanged board once for all calls, answers reads without the family lock and says where an owner's call spent its time (svc in gate_waits_parts / orphan_replies_parts); ab_bench --daemon (R16682 A) (`75a51d8a`)
- wait_commits plan skips a claimed card that waits on nothing (merge record kept, waiting None) (`fe36318d`)
- a recheck gate (merges:, count:) and its before/after figures of a plan's card start at the plan's landing in base, not at the merge into the plan's branch; the instance record of a recheck still counting is not archived (`71444948`)
- daemon-wake rule no longer says a reconcile point wakes an idle worker (R16888-11) (`d52fbe7d`)
- the refused-step reminder fires on making or deleting a tag, not on listing tags or on the word tag elsewhere in a git command (`ea10ce24`)
- a knowledge review and the cards it sets off carry modify: prompts: they correct rules, their triggers and tests without the user's tick; the modify guard and ab done keep them to those files (R16888-7) (`a811dc0a`)
- a rule or prompt goes into the review when the code it depends on changes (watch:), and the prompts in the program are listed there too; a new text nobody sorted fails the tests (R16888-8, R16888-9) (`a30ab728`)
- the prompts in the program gone through once: 15 reworded (a sentence said elsewhere, an option or field that is gone, a metric never measured), start-worktree-fix points at the card's steps (R16888-10) (`75b85a1f`)
- the modify line of a card says only whether it may change things; how to work is in the start rule (R16888-10) (`f2c93dd8`)
- ten texts an instance reads were sorted as no prompt (the Quote block, the resume after a usage limit, the executor's note, plan-format problems, proposals, plan init): listed now; plan init names anchor: and drops the 10-line cap (R16888-1, R16888-5) (`0a893ad9`)
- master up to 71444948 brought into plan/R16896, with the conflicts as R17058 solved them and the 16 texts master gained sorted in the prompt list (`e5cc941b`)
- the repair card of a plan's landing is known by its own carries mark, not by the daemon's registry, so one started in the same second works on base too (`388bbce0`)

### 2026-12-15 (GitHub `3878b84` → `14c964c`; 7 commits, 28 files, +1044 / −766 lines)
- ab publish --tag vX.Y.Z: one annotated tag on the remote branch tip, for a user's item (the user's R13816=A) (`f87b580`)
- gate_waits no longer re-parses rolled action-log day files each tick (`efdc868`)
- mark worktree released only when its folder is gone (`b9b5387`)
- tests never write the real global policy file outside conftest (`5b614f3`)
- Plan rule's root-cause trigger also fires on a question back or an instance granting the fault; brief limits become a fixed budget (`93b2ccf`)
- brief says each rule once: drop the head's 'you end when it is handed in', 'ab post prints how to wait', the split step's 'its output says how to go on', wait's --fields-file, the long done pointer, 'a refusal names the JSON path'; knowledge pointer names 'knowledge rules' only without the hook; Thread so far header drops 'ab show for the rest'; brief limits lowered to the new lengths (`2da4bf6`)
- daemon status shows the current step and idle wake time instead of the last tick's age (`14c964c`)

### 2026-12-14 (GitHub `b26459c` → `61c661c`; 52 commits, 98 files, +8374 / −1252 lines)
- the owner executor is started and kept: daemon tick (beside the board service), daemon start / watchdog (ownerexec.ensure); it runs under a launcher and restarts on new code (Keeper.restart_due), stops on terminate / policy owner_executor off / no daemon for 10m (Keeper.should_stop, power.terminate -> ownerexec.stop); restart:daemon is met once the daemon and the owner executor both run the commit (headclock.plan_restart_waits, loaded.check_now); the executor's pause wakes on an instance process exit (procwatch, cli._executor_wait); the console's Daemon card shows it and its last tick (`02037c3`)
- merge queue: not_found() also reads pytest 'ERROR: file or directory not found: <file>' (a test file the branch adds), on top of R14830's probe; rebased onto master (R14849) (`1c28d7c`)
- the owner's ab goes through the board service: boardclient.SvcBoard (owner token, /api/member/call; memberwork.board_call with view/select/inbox/check_restarts/guard/touch/drop_alive extras); cli.py, handoff, publish, ab plan knowledge near|hints use it; modifyguard/causegate guards ask the service (board_unauthorized/board_held_facts on its side); no service = exit 5, no local fallback; tests answer in-process (AB_BOARD_TRANSPORT=inproc); noboard_ab acceptance; ab_bench --via owner (`a4e8761`)
- tests/noboard_ab.py reads its board argument only when run (pytest may import it) (`07bbf93`)
- tests/test_boardsvc.py waits for the board service's record without comparing its pid with Popen.pid (a Windows venv launcher's pid) and without a 30 s deadline (`cf1d5e5`)
- members.held_claim counts cooperate.json writes so a decision written between its look and its wait is not missed (lost notify); test_apply_approve_open waits for the join watcher with no deadline instead of the page check's 2 s (`14a1836`)
- R14812's owner executor acceptance end to end (test_boardsvc.OwnerMemberAcceptanceTest) on master's start_service (`63eb805`)
- process-spawning tests (members join, boardsvc) wait on the server's own release, no deadlines; boardsvc service started without the venv launcher (`d0aed03`)
- the console's board reads go through the board service: boardview (POST /api/member/view: state/tasks/waiting/card/titles/route/workloads/summary, owner whole, member memberview cut, ETag/304) in boardsvc; ui/boardconn (one connection per family: owner token to this machine's service, inproc in tests; Mirror of /api/member/items for Sessions/attach/overview); App.state = service state view + local parts from the mirror (reconcile.local_view, Snapshot(board=)); MEMBER_GET routes, member /api/state, picker counts, /api/events summary use the views; no service = 503, never a local read; items_view skips the replay when board.jsonl is unchanged (`37faf23`)
- merge train stops one test after 600 s and names it (brickyard.testlimit pytest plugin, -p via run_tests); 7200 s whole-run cap stays as backstop (`3700120`)
- a failed merge whose repair card merged counts as landed (as the repair's commit) (`9e69843`)
- members._read/_write retry a Windows sharing violation instead of reading it as a missing file (`193f5f0`)
- console opens its wake port before writing console.json, so the daemon's one restart ring is never lost (`8364b0b`)
- the global modules reach the board only through the board service: reconcile (SvcBoard.scan: new events + alive/ + the snapshot when it changed, folded here), plan upkeep and knowstale cards (the caller's clock as 'at'), spechook, ab plan show|run|knowledge stale|audit, knowaudit, ab compact; a card's result to its origin family via peer_board; no service = exit 5, the daemon tick skips reconcile that round (reconcile_skipped); boardclient doc lists who still opens the files and why; tools/ab_bench.py --scan (`f6fa9b5`)
- a board service still on older code (400 'method: one of') is a ServiceError, so the daemon's tick skips reconcile that round until the service restarts on the new code (`4d4d180`)
- boardview (R14993, the board service's views, run in the service process) is a listed Board( maker in the GlobalModules test and the boardclient doc (`5a94760`)
- the console's board writes go through the board service: ui/actions writes on boardconn's write handle (Conn.board = boardclient.SvcBoard, one owner call each: submit, quote, answer + grant, cancel, read, route, assign, Playbook card, the done items of Goal/preferences/memory edits) and checks the cards of the connection's mirror (_snap; an answer re-claims a lapsed claim the mirror still shows); boardconn.register/for_family (App.conn's connection is the actions' one); memberwork OWNER_CALLS + grant, assign; plan.post_manual(board=, items=); /api/assign = actions.assign; /api/member/* with no service = 503, answered in the console only under AB_BOARD_TRANSPORT=inproc (`0328b47`)
- the daemon's global tick reaches the board only through the board service: boardport.owner_port (owner token, kept per family, incremental items{since} with claims/expired leases/touched cards, children rebuilt, resync hourly/after compact) is core.Tick's default port and the head view's; RemoteBoard owner mode serves the global calls via /api/member/call (memberwork.OWNER_CALLS + grant, reopen, release_user_wait, settle, resolve_met, apply_rechecks, resolve_expired_waits, release_dropped_waits, mark_merge, compact, resolve_proc, retire_alive; extras resolve_restarts_keyed, give_back, board_records); Board.resolve_gates/fire_rechecks split into judging (gates_met, plan_rechecks) and writing halves; cli mark_live/notices, loaded.check_now, selfrestart.pending, watchdog notice use owner_port; no service: the tick logs board_service_wait once and runs only board_service; tests: ServicePortTests, OwnerPortTests (`7f0c90d`)
- console push driven by the board service (`5b37ea2`)
- finish() saves the registry itself after ending an instance (`ca93041`)
- ServerBase points the MCP gateway state at the test's own empty dir (`a59a01a`)
- member executor self-update tested against the host's real /api/member/cards route (boardsvc.answer -> held_cards host.code -> pull when idle -> RESTART -> new code_head); the feature itself is R14574's memberhome.Home.check_code (`625c84a`)
- global work runs on events, not on the full sweep (`698be30`)
- overlap check never merges/holds a card behind one whose after chain waits on the new card's ancestor (`f79d31a`)
- test_ui ServerBase.tearDown closes the push streams before removing the temp dir (`2aab995`)
- console stops touching _board files: proposals read by the service's views (boardview.read_proposals), image attachments saved under _runtime/attachments, decide/reconcile read only the daemon policy; source check that ui/ opens nothing under _board (`0c8da8f`)
- the shared board's reads go through the board connection: Families.shared_state / shared_view read the host's board service views (boardconn.HostConn, POST <host>/api/member/view with the member token), /api/state plus this console's families and console, ETag of the whole reply; sharedproxy.forward keeps only the writes; host unreachable = 502 {error, reason, detail} (ConnError.reply, also in _guard), an empty non-200 body = console_off; a member's state view carries the Model / Effort pickers' lists (views_sessions.picker_lists from adapter.json, no sessions built); tests: JoinTwoConsolesTest.test_every_console_reads_from_the_board_service and the shared tests on the new path (`fded522`)
- the console reads no board file itself (R14993-C) (`8fe6d04`)
- tighten the ui/ never-opens-_board source check: drop the two temporary R15248 entries (ui/server.py, ui/famadmin.py) now that R15248 has landed (`c56791a`)
- the daemon tick starts the board service with no console too (core_console.board_service / service_home: the console's home, else the family whose service record serves this one, else this family); famcount reads every family's board through that family's service (served_board_records, owner call board_records; no service = an error of that family, no file read); boardclient's exception list updated; tests: EnsureTest.test_daemon_tick_starts_the_service_without_a_console, FamCountTests.test_sibling_board_read_through_its_service_not_its_file (`54c15db`)
- the owner's console shows whose executor is offline: boardsvc.answer notes each member call but watch/version (members.note_seen -> _runtime/member_seen.json, throttled 30 s); members.executor_state/executor_text (offline after 3 min, never); queue_lines puts it as the member card's red stuck line + queue.executor; Cooperate member rows and the member badge show it; docs/ui.md Member cards; test: MemberRunnerApiTest.test_owner_sees_whose_executor_is_offline (`561d11a`)
- one watchdog per machine keeps every Started family and every member executor up: watch list ~/.brickyard/watchdog.json (watch_family/watch_member, run_machine, ensure_member), one scheduled task 'brickyard watchdog' (task_command -> machine_main; the per-family task of before removed by Start/Terminate); console Start/Terminate (ensure_task/remove_task) put the family on / off the list, a member's executor launcher (memberhome.supervise watch_self/ended) registers at start, leaves on exit 0, writes last_exit.json; a crashed executor (member's: launcher gone; owner's: record left behind, ownerexec.ensure gate) is restarted at most CRASH_LIMIT=3 times in a row, then left down with the reason (status.json problems.watchdog / one board notice), power.start resets the owner's gate; docs and cli help no longer call it an install to ask about; tests: MachineWatchdogTests, OwnerExecutorCrashTests, ensure_task/remove_task tests rewritten (`ba2e8ae`)
- test that a failed merge landed by another card's same change counts merged (content rule, R11095-4) (`7600e4e`)
- a worker stopped by the per-test limit ends the whole pytest run (xdist --max-worker-restart 0), train and precheck alike (`73dac7d`)
- refuse any wait that closes a cycle (post --after, placement, ab wait), one walk in board_cycle (`687d8e0`)
- merge-queue tests: no worktree prune before deleting tmp, commit sha read from files, member remote+clone from a template (`669ae3b`)
- merge train ends the whole xdist run at the first worker the per-test limit stops (testlimit: triggershutdown in pytest_testnodedown, --max-worker-restart 0); loadgroup no longer re-runs the hung test until the 7200 s cap (`8b64507`)
- precheck runs the selected tests to the end, no whole-run limit; half the suite or more runs it all and the train skips it (`c09ff38`)
- one pytest run on the machine at a time: the merge train's suite and each precheck take turns with all cores (mergequeue.test_turn in run_tests, lock.test_lock_path); waits with no deadline, says who holds it, the run's children and non-pytest commands do not queue (`30d0555`)
- owner executor ticks when rung or due, each step by its triggers (R15527-1) (`1e9b5f3`)
- daemon and owner executor no longer share a lock over a whole tick: the working half holds work.lock, registry saves merge what each changed (`3ed15e9`)
- a new card's start / scale proposal is written at the board event, not after the daemon tick's slow steps: daemon/proposer.py (one thread per family, woken by boardwatch.subscribe, runs reconcile chores=False under reconcile's own lock while the owner executor runs, policy from the last tick's note_policy); hand_over rings the owner executor (ownerexec.ring -> wakeup.ring_executor, R15611's wake socket) when the open start / scale proposals changed, also after the tick's reconcile / reconcile_end; tests in test_boardport (`14f79d9`)
- cli._owner_wait asks the Keeper only once keep_every has passed (a kept keep_at moment), not whenever a listener wait timed out before the due end: a wait that woke early (Windows timer granularity, load) made it return check()'s code instead of None at a due moment; test_owner_wait_early_timeout_is_not_the_keepers_turn in test_boardport (`6bd8c71`)
- the owner executor rings the console after its tick, so instance starts/stops show at once (`3d6ec98`)
- Daemon card says what the proposer, the owner executor and (only when wrong) the daemon do; no next check / last tick (`c9746a9`)
- orphan_replies and gate_waits no longer rescan the whole board per question/gate each tick (`6c6e272`)
- buttons return on their reply (no awaited full-state rebuild); Done cards in /api/state folded only, full card fetched on expand (`73c6d08`)
- /api/state names its parts (Server-Timing) and rebuilds faster: card-id regex kept across builds, instances.json read once per pass (`94bce5a`)
- a 304 state view still carries the board service's build parts (X-AB-Took header), so /api/state's Server-Timing shows svc-* when the board result did not change (`91db0c9`)
- console /api/state: count: gates in Monitors no longer refetch every family's board and rematch every record per request (other families kept COUNT_EVERY, own family's counts carried: famcount own_tail / tail_count, board_waits.echo_key); python -m brickyard.ui.profile profiles both legs (`fdea65f`)
- board service state build reads only what was appended: Board.events_shared / read_log_shared (board.jsonl tail cache, used by memberwork._owner_scan), read_decisions kept per file signature, reconcile(render=False) for the Snapshot, one AnswerIndex per Snapshot for awaiting_followup, eta_of state check before settings (`d86be59`)
- split mode: only the owner executor writes instance status files (no ghost live from the daemon tick's older registry) (`61c661c`)

### 2026-12-13 (GitHub `24ad765` → `14df4b5`; 39 commits, 116 files, +17072 / −2316 lines)
- cloudsync: say why the cloud fetch stays every 5 min (GitHub cannot hold a request) (`5363534`)
- Console: --detach, Start without resume, in-page dialogs for VS Code (`c42164a`)
- Adapter manifests: describe API keys and CLI sign-in (`174ca83`)
- Console: refresh on demand, and a summary endpoint for shared boards (`dfefffd`)
- Add a VS Code extension in vscode/, with docs and tests (`8401e68`)
- VS Code extension: add a Simplified Chinese translation (`b3ead8c`)
- daemon woken by a local socket instead of polling token files; instance exits known at once; safety net 1h; compact/archive/memory snapshot only on change (R14137-3, R14145-2) (`4b13b5b`)
- take the Chinese translation out of the repository (`fb4bb95`)
- member side waits on events instead of polling (`f10c444`)
- every card names the model and effort its instances ran on (console card + ab show) (`0505499`)
- console page and console process told of changes instead of polling (R14137-1) (`8ce6606`)
- shared board tab opens the page with ?embed=vscode and uses its own #ask-dlg dialogs; drop the extension's dialog shim (shim.js, /__brickyard/dialog, onDialog) (`c4cc099`)
- console Effort is a slider in the New task / Quote box (R14186-1) (`5135ebd`)
- index.html: close #help-dlg and drop the conflict markers c42164a left; test that no tracked file keeps a conflict marker (`abe963d`)
- JoinTwoConsolesTest: reject pending join requests and wait for the join watcher before the host's temp dir is removed (WinError 32 on cooperate.json) (`d35ad75`)
- (auto) changes left uncommitted at ab done (R14186-1 + R14170-1 思考强度滑块、删扩展覆盖菜单和模型名查询；summary 改推送并删定时查询) (`7f41acd`)
- rename the push refresh async followUp to refreshOpen (`09f441a`)
- watchdog docstring: Start registers the task itself; host/member is per family, not per machine (R14409-1) (`087c278`)
- Plan rule: read-only work the user settled is done this round (or a Plan child card), not a checklist item (`60f0846`)
- member API 3: items (scoped fold, seq cursor, hold), wait, hand_over, note, read, batch heartbeat (`d38f618`)
- one composer box (composerBox) for New task and Quote (`f59768f`)
- daemon executor mode (working half only) and a board port: LocalBoard (today's Board) / RemoteBoard (host /api/member/* v3) (`1268309`)
- console ? help: how to make an existing project a plan family, and how to work with others (`e93e35d`)
- member instance ab: wait/note/read/cause over the API, proc local; modify guard and cause gate read the host board under AB_REMOTE (/api/member/cause, /api/member/guard) (`bdf58a7`)
- memberhome: the member machine side (runner.json config, clones from the host with the ab/* pre-push hook, family folder, member name, this machine's budget, identity, status.json) for daemon executor --member; runner uses it, console reads memberhome.console_status (`bfb00b0`)
- member executor starts on this machine's own model/effort; a refused one is left out next time and the instance told (`6f7516d`)
- executor mode: per-card ab/<id> code and knowledge worktrees (made after the preclaim, kept until the card is done or cancelled; worktrees key '*') (`3b2d99a`)
- member API fits the executor's RemoteBoard: items carry events, /api/member/deliver (Board.hand_over), /api/member/resolve_proc, executor posts/notes without instance, member proc: waits met on their machine, host counts live m.* instances (`92d9470`)
- executor instances get their AB_REMOTE file (remote.instance_file) and env; removed at finish and swept each tick; no context rotation for member instances (`a86b079`)
- member restart waits hand the card branch in and the executor meets them (`5aa5755`)
- member executor self-update (host.code, api 409, launcher, deps) in memberhome; runner run/once/status a shell over daemon executor --member; runner loop, runner_agent/runner_pick removed; card worktrees '*' in policy overrides (`0d8101e`)
- member gaps acceptance end to end (test_boardport.MemberGapsAcceptanceTest); executor instances' AB_BOARD is <family>/_board so ab proc registers where kept_procs reads (`2deb666`)
- member's own console shows its executor's instances and their live turns (local only) (`e9694c8`)
- member instances rotate at rotate_at_tokens; handoff under AB_REMOTE posts the record on the host and keeps the claims; the executor moves them to the successor (RemoteBoard.move_claims), whose AB_REMOTE file names predecessor and hand-off; gap5 acceptance test (`504ecae`)
- tools/ab_bench.py: cold-start timing of the owner's ab show/post/claim/wait/done/list on a board copy, local or via the board service (`72a9c07`)
- board service (python -m brickyard.boardsvc) as its own resident process serving /api/member/*; console forwards to it (answers itself while it is down); owner token (members.owner_token, loopback only) with whole-board scope; /api/member/list and owner-only /api/member/call (cli.py's Board methods); daemon tick and watchdog start it (`5eb40f9`)
- owner executor foundation: daemon executor --owner (ownerexec: board service + owner token, record ownerexec.json); RemoteBoard owner mode (own instance names, unassigned cards, alive/ran via /api/member/call, proc gates without members'); Tick.member_exec splits member-only behaviour; while an owner executor runs the daemon skips observe, EXECUTOR_STEPS and start/scale proposals; registry read under daemon.lock (`90b0bd8`)
- the owner executor starts by the daemon's rules: owner_starts acts on the start/scale proposals of the daemon's reconcile (proposals.json) through core_starts.proposals/do_start, with the plan's workloads (executor, Desired, Max) and status-live instances (owner_view); while it runs the daemon does nothing with those proposals but keep their holds (`0818a08`)
- merge train: a test not found on base (or a stack prefix) is not failing there (`14df4b5`)

### 2026-12-12 (GitHub `394b0c8` → `31475bd`; 16 commits, 69 files, +1594 / −980 lines)
- account switch in the console wakes every family's daemon (turn-end token) (`86f4b4a`)
- README: selling points from the k8s-style design (one round = one card), fix stale claims (audit 11,12,13,23,24) (`d2423ac`)
- commit skill trigger matches a git commit anywhere in a command chain, cd <dir> as its dir (`a0633af`)
- docs match the code (audit 8, 15-20) and say one card, one instance (`e7b04e9`)
- expired-wait release re-checks the card is still in that wait; append starts a new line after a torn tail (R13868-3, R13868-4) (`275cbea`)
- knowledge staleness: a failing git log is unknown (not cached, mark kept), repo names match case-insensitively, a date as_of counts from the start of the day (`68e8bf6`)
- precheck/merge queue list test files in subdirectories of tests/ too (R13868-6) (`644e660`)
- reconcile unblock/stale no longer point an arbitrary idle instance at a card (one card per instance) (`91ff6d6`)
- remove the cold wake and the wake fallback to any idle instance; one card per instance wording (`88c9ca3`)
- restart-wait verdicts keyed by the wait's target, not only the card id (`dbf42a2`)
- check knowledge on use: tag stale entries in the start brief and file hook, ask workers who read the anchored code to stamp or rewrite them (`466ac40`)
- plan lint reads the repo mapping from plan_dir, not the knowledge dir's parent (`6febe1b`)
- knowledge anchor file#Class.method watches that class's method (symbol index keyed by dotted path) (`23346ae`)
- question cards whose every answer changes code carry --needs-changes; the console's answer box asks for the Allow changes tick (`40cb604`)
- ab wait --on user refused when the card posted no card to the user in this claim (R14066-1) (`a90e133`)
- console ? help button: the three controls that matter, Chinese and English (static/help.html) (`31475bd`)

### 2026-12-11 (GitHub `bf75802` → `a201b0f`; 19 commits, 50 files, +2541 / −1614 lines)
- trim start rules (principle): drop citation-only card ids, fix stale brief/stale_if lines; headless-must marker for the sort step (`69a00e9`)
- trim start rules: drop duplicate 'do it' in start-sort-change, history note in start-sort-discuss brief (`f645ec5`)
- console Memory section: add/edit/delete every memory kind through one path (R13306-2) (`a253b39`)
- family picker count = Needs you + Alerts (member: cut Alerts); tooltip splits the two (`2dec960`)
- knowledge: one keep / rewrite / delete review called up on write, code change and unused (R13311-1) (`244a0e2`)
- test_knowledge_home checks the tracked file with git ls-files (knowstale._tracked is gone with the age delete) (`0f4e4bb`)
- remove knowledge archive layer, condense cards, 6KB/5-per-file/Direction-10-line/state-zone caps (`6dd88cf`)
- knowledge home test expects git rm, not mv into archive (`2c9759c`)
- goal / direction lines, rules, preferences and the two configs go into the knowledge keep / rewrite / delete review when written or changed (R13311-1 / R13315-1) (`2c190df`)
- Goal / Direction checked against the work: ab done asks once when a card's commits or result touch a line's names or terms; ab plan lint reports lines that read as state or name gone code (R13319, R13315-1) (`b170561`)
- user preferences as fixed form controls (language dropdown, explanations radio, read-only ask_user_for checkboxes, style box) instead of editing config.toml text (`78339c6`)
- reword ask_user_for note so the app.js identifier check passes (`598aa47`)
- preferences get their own Settings section in the drawer; default style moves into principle skills, style becomes empty extra notes (`4651343`)
- test_waiting uses a 12-char sha (a 7-char prefix can collide with a tree object) (`582cef1`)
- drop a conflict marker line left in app.js by the rebase onto R13679 (`24cd7e5`)
- settings drawer: drop the This plan group; Memory rows get Open folder / Copy and the Goal box (`f3b20a9`)
- no 'proposal(s) not yet recorded' alert for a terminated family (`5ce63f1`)
- test_gitserve tearDown waits for the server's git transfers to end before removing the temp repos (`9f9b2a2`)
- knowledge rewrite keeps a number's scope, no moving sentences, replaced number names its result file (`a201b0f`)

### 2026-12-10 (GitHub `bdaac9e` → `2f548b6`; 99 commits, 234 files, +30534 / −11360 lines)
- Sync with upstream 580813b (`c3cd181`)
- Sync with upstream c2d3f7a (`e624c75`)
- Development moves to this repository: every change lands here directly from now on (`228fb8d`)
- drop every code-repo mechanism that existed only for knowledge (R11095-2) (`ce5530d`)
- Daemon card says the next merge round once (summary only) and drops the instance count (`16f6939`)
- commit rule: tests follow delete-or-change-before-adding; new tests go into the module's test file, not a per-card file (`75ed6d0`)
- remove the public mirror (mirror.py, ab publish's publish_mirrors.json branch, its tests and docs) (`adce7bc`)
- knowledge stale marks keep the 'names changed' part (cut the commit text, not the names) (`5ca8e26`)
- merge queue records per-test timings (pytest --durations=0) of each passing full suite in _runtime/test_durations.json for Reflect (`75bd628`)
- denied skill commits in the repository that holds the file (the knowledge repo), not the plan folder (`10f6818`)
- plan skill to one sentence; drop Direction/Goal Ledger and the where-things-go list; checkable stale_if (R11567=A) (`6d6987a`)
- knowledge-worktree skill: undo via Edit back / delete / git revert, no checkout -- (`ffca6bc`)
- daemon-wake names the card the worker holds; no inbox / claim / flush the plan (`3732959`)
- ab publish scans with mergequeue push_guard; drop its own scan and the commit-tree snapshot path (`a89adae`)
- ab done's precheck makes [tool.brickyard.regenerate] files again and refuses when one changed (`7fe58db`)
- Plan card checklist hand-in refused once with commit's No patches sentence (skill plan-patches, cli._done_gate) (`8bdd6e0`)
- plan-patches stale_if without braces (it goes into the Reflect card) (`c7a341d`)
- split daemon core.Tick into core_*.py mixins: merge queue/deliveries/cloud sync/landings move to core_merges.py; shared helpers and constants to core_lib.py (re-exported by core); empty mixins for the other blocks; precheck maps core_*.py to core's tests (`5895b01`)
- knowledge re-stamp check: no hit from import/comment lines, test files, edited lines keeping a name, common names off their definition, or an as_of outside the replaced history (`a813c09`)
- test_resident: runtime http_timeout 3600 so a slow /health under the full suite is not read as Unreachable (settle returned early / health ok None) (`471ec1c`)
- move Tick's wait-settling and housekeeping steps (plan_archive_cmd, archive, retire_marks, compact_board, memory_snapshot_root, memory_snapshot, wait_commits, restart_waits, gate_waits, deadline_waits, user_waits) unchanged into daemon/core_waits.py WaitSteps (`c48e5a5`)
- move instance lifecycle steps (observe, status, stopping) from daemon/core.py into core_lifecycle.py unchanged (`c9bd31c`)
- move proposals, start_instance and the start helpers (accounts, model/effort, worktree, authorization, preclaim, brief, send, request_stop) from core.Tick into core_starts.StartSteps unchanged (`98478db`)
- move Tick's 5. rotation, 5b. cancelled while worked on and 6b. Quote to the warm session steps unchanged from core.py into core_handover.py (HandoverSteps) (`81cf7b9`)
- move cooperation/cloud sync steps (cloud_sync, cloud_join, cooperate_switch, funnel_checks, cooperate_switch_done, merge_sync_done, push_guard_notice, knowledge_sync_done and their module state) from core_merges.py to core_cloud.py CloudSteps, unchanged (`6cc0323`)
- move daemon core.Tick wakes/orphan replies/kept procs/eta holds to core_wakes.py (WakeSteps) and console restarts/denials/grants to core_console.py (ConsoleSteps), as-is (`456528f`)
- merge test files of one module: test_briefs.py (headless+flush+baseline), test_router.py (fallback+triage), test_release.py (+follow), test_board.py (+unblock_list, +checklist_chain); no test dropped (1593 collected before and after) (`8866b87`)
- [merge] test-failure card no longer says the failed tests were rerun (the train reruns nothing since R11189) (`ff40a50`)
- finish the core.py split: drop core.py imports no step uses any more, move merge_fix to core_starts and MARK_KEEP_S to core_waits, delete the emptied section comments, name each block's core_<block>.py in the module docstring; drop an f-string without placeholders in core_merges (`2116a78`)
- card_merged checks only the card's independent tips (merge-base --independent): an earlier commit its own later commit rewrote no longer reads as not merged (R11635 was auto-dropped that way) (`7b2ece0`)
- a start step failing after preclaim gives the claim back, removes the worktree, tells the user once per error (`0b077bf`)
- knowledge repository commit check (R11968-3): pre-commit/pre-merge-commit hooks installed by the daemon refuse unreadable skill files and entry-lint problems (`262b77b`)
- knowcheck: git calls hide their window (R4705) (`1425bef`)
- test_poke_between_tick_end_and_wait_is_not_lost posts from the idle hook (after the check, before the wait) instead of a racing thread (`fd72684`)
- runner shows when git user.email is missing or not a GitHub noreply address; member setup step in docs/ui.md (`bc9750a`)
- the host serves the family's code and knowledge repositories to members as git remotes under the console (/git/<family>/code|knowledge, git http-backend child per request, member token as a request header, a git namespace per member holding a copy of base and their own ab/<id> branches, push only cards their runner holds); the runner clones both from there by default (`9b860ae`)
- tests commit under a test git identity so a clean machine (CI) passes (`5ff8906`)
- the merge train takes a member's delivery from their namespace in the host repository (pushed over gitserve), no GitHub fetch; once it lands the host deletes that branch (update-ref -d with the landed commit as old value) rename: remote_deleted -> branch_deleted rename: remote_output -> branch_output (`7a57861`)
- knowledge a member's card writes goes back through the host (`fa638e5`)
- member setup and runner hints use the host's address only: docs/ui.md drops the GitHub collaborator steps (no account, invite or fork; runner.json needs only family_dir), runner.json naming repo / knowledge_repo is refused with a delete-these-lines message, knowledge hint and memberwork docstrings no longer name GitHub (`73328d4`)
- merge record carries the base commit that landed the card (landed), for normal trains, member deliveries and merge recovery (`94791a4`)
- one root-cause rule before the first code change replaces the three no-patches slogans (R12148-1) (`8baaa1e`)
- recheck expired with no counted event closes without a card; second-round recheck card asks new cause vs same approach (`d0c29f6`)
- a card's first code edit is refused until its cause is on record (causegate, a PreToolUse part of hook_entry for Write/Edit/MultiEdit/NotebookEdit inside code repos and worktrees): ab cause <id> --wrong --first --lost --delete --repro, or --not-a-fix <why>; written as a note on the card in those words with its time (Board.record_cause, fold keeps it as cause; ab show names it) (`b88a922`)
- head thread view carries reg.data deliveries so merge_landings plans stop failing (`befc918`)
- recheck counts over every family, before and after the change, by the daemon (R12144-2) (`bb8e1bd`)
- recheck rule leaves the product (now the brickyard family's set-recheck skill); recheck field brief no longer names it (R12144-1) (`410ea2d`)
- a Plan card's checklist items carry a cause (result_schema checklist[].cause: the five fields of a fix or not_a_fix, refused without); the card posted for an item inherits it (causegate.planned_cause via its parent's Quote chain), shown in its brief and by the gate; a fix cause is taken over only with ab cause --confirm <failing output now>, a repro that no longer fails needs the cause found again with --not-reproduced (R12148-3) (`f883ae9`)
- console checklist cause labels in English (static files are English only) (`fd80ca7`)
- restart waits are judged by the commit the card landed as (merge.landed) by plain ancestry; content trial merge, other-repo sha lookup and commit-lost release removed; dropped branch releases the wait; can't tell is listed (console: cannot tell); a branch whose cards are merged with landed is deleted by that record (`e8045a5`)
- guardrail metrics: once a day the daemon judges a family's fixed set (.brickyard/guardrails.json) over every family's records for yesterday against the 14 days before (mean + 3 sd, min_excess) and posts one card only when one is above; every day logged as a guardrails action (R12144-5) (`8be53c4`)
- auto-drop half-done worktrees of cancelled or redone cards, saving a patch first (`29eba38`)
- orphan worktree sweep (`6812d11`)
- resident does not count a result that ran no turn (num_turns 0, success, no cost: claude's per-failed-agent notification) as an unsolicited turn nor let it replace unsolicited_last; unsolicited_t still moves (`4d3a640`)
- an empty 'success' result (subagent failure notice: 0 turns, no cost) no longer clears the plan-limit cut (`3456618`)
- end-to-end test (daemon + resident supervisor + fake agent): an own turn refused by the plan limit, then empty results (num_turns 0, no cost), still leaves the instance cut off; it is handed on to a switched account, else resumed after the reset. fake_resident: REFUSED <t>, telemetry carries num_turns and plan usage (`eb13917`)
- remove the Quote-to-warm-session path (R4353) entirely (`cd90654`)
- commit rule: measured numbers go into a knowledge entry anchored on the measured code, not into repo docs (R12636) (`e53fbf9`)
- modify:no step points at ab rules root-cause before a proposal (the root-cause hook only fires on an edit) (`774eabd`)
- test_refusals: each check names its step and carries the HTTP body / git output, so a failure in the merge queue's truncated output says which step and why (`7794e9e`)
- knowledge rule 3 — an outdated measured number is re-measured or deleted, never kept with a 'measured before' note (`8161dde`)
- Plan rounds answer the four root-cause questions before listing items; checklist cause copies them (R12698-1) (`5a7efca`)
- Plan cards ask in their result, not with a question card (R12670-3) (`0fac8db`)
- Plan checklist holds only what the user settled; may be partial or empty; no instance choices or implementation details (R12670-1) (`deb09d3`)
- ACP adapter driving vendor agent CLIs (Gemini CLI first) (`6429f1c`)
- ACP adapter defaults to gemini --acp (Gemini CLI 0.73 deprecates --experimental-acp) (`8cbc93b`)
- codex adapter: private CODEX_HOME, env allow-list, failure kinds, plan usage from the session log (`69c9bcf`)
- Electron desktop shell around the console (desktop/), ui --ensure (`308e6d2`)
- codex adapter: name the free plan's 30-day window, treat rate_limit_reached_type as 100%, test the real CLI 0.175.0 log line (`07b29ec`)
- ACP adapter runs Gemini CLI on Vertex with the existing AB_GEMINI_SA_FILE (vertex_sa_env), so vertex users move over with nothing to do (`a777de3`)
- remove the gemini and vertex adapters (the acp adapter replaces them); the tool loop DeepSeek still uses moves to adapters/deepseek/tool_loop.py (`3356e07`)
- DeepSeek runs Claude Code on DeepSeek's Anthropic-compatible endpoint (runtime_claude option api); the own tool loop, its client and brickyard.llm are deleted (`a471e0f`)
- remove the decorative 'ab' logo from the console header (`535d173`)
- Codex agents use the user's own ~/.codex by default, memories off; codex_home='private' keeps the R12787 home (`64def4b`)
- a member's runner starts with the member's own default model/effort, not the owner's card pick (R12888-1) (`5d305ff`)
- a family's approval classes live in its .brickyard repo (approval.json); a member's brief reads them from the knowledge clone instead of an empty family policy (`13a7a4a`)
- push_guard scan as an ordinary test: the merge train sends a branch with a forbidden word back (`9b16f20`)
- Audit Playbook (playbooks/audit, default off; a family turns it on with policy manual_skills): finds what to audit from the family's knowledge or asks the user, then runs expert's review/run.py audit; a project with no topic gets the checkup first, the topic asked after (Q18), one copy in the package (Q19) (`c1322c2`)
- gittrack.toplevel: only 'not a git repository' means no repo; git that fails to run, times out or errors otherwise raises, so the claim records git_error instead of silently tracking nothing (test_git_errors_never_fail_claim failed once under the full suite) (`e948de0`)
- remove the --make-shortcut .lnk maker; the desktop shell's installer makes the shortcuts (`7a5a01d`)
- judge background notices by num_turns, not cost (a subagent notice carries its cost; R7127) (`d99bc56`)
- the card drawer draws a card as Tasks draws it expanded (taskCard over /api/card's task = _task_card): earlier rounds and quoted rounds folded, Quote / Mark read / Rewind row; a notice keeps the cards it points to open; the drawer's own spread of notes, sub-cards and named-by is gone (`56d988b`)
- test_console_ux follows taskCard's drawer flag (`00b61b3`)
- test_push_only_a_held_card_into_the_members_own_place names each step and carries git's stderr, so a full-run failure says which step and why (`04d64a8`)
- card ids of another family are written <family>:<id>; console and ab show look them up on that board (`c897082`)
- Tasks column passes only the card to taskCard (map index made every card but the first a drawer card) (`47d630c`)
- audit playbook audits only the family's own project, topic from Goal + positioning knowledge (`2b34f56`)
- precheck runs the commit privacy scan every time (R13151-2) (`eca4b73`)
- a restart wait whose branch is not on master shows its merge step (queued / merging / failed + repair card) in Monitors and Tasks; restart named only once merged; merge_status gains failed and finds merging by branch (a parked card has no instance) (`7e6175e`)
- cards that change the same file are merged into one (open) or held --after it (started); ab post --touches, else the code paths a card names; split hint drops 'same file: --after' (`b81a672`)
- merge train runs nothing twice on one content (quick stage skips what passed on it, then only the rest of the suite; commit privacy always runs); a failed test card carries the failure section, whole output kept in a file (`513fcc4`)
- git transfer slots per console server, not per process; no 10 s request limit in test_refusals (`5a69935`)
- Audit playbook on by default for every family (`fb79e61`)
- precheck gate passes its env to check, so the privacy scan sees gate's plan folder (test_privacy_scan_refuses_at_done failed under ab done) (`005fc95`)
- merge train writes one changelog section a day under Cooperate (`c54d742`)
- test_transfer_slots_are_per_server waits until the held fetches hold every slot, fails if one is answered, then asks for 503 once (no endless loop) (`e13355d`)
- denial_key keeps a quoted argument with spaces as one word (`a1683bc`)
- settings This plan lists guardrails.json and approval.json (R13306-1) (`b685dd9`)
- trim shared jit rules and playbooks (history, duplicates, time-window stale_if) (`2f548b6`)

### 2026-12-05 (GitHub `f3664ad` → `2858e4a`; 3 commits, 17 files, +355 / −66 lines)
- merge queue syncs base with GitHub before and after each train while Cooperate is on (`7934eb5`)
- console drops the Waiting on you column; its rows are an Alerts block on top of Sessions & processes (`7f6bb9c`)
- public mirror always leaves out .brickyard/ and refuses if any is left (`2858e4a`)

### 2026-12-05 (GitHub `b70f46a` → `20eabf8`; 16 commits, 50 files, +2116 / −710 lines)
- daemon, console and watchdog start the [release] run copy (brickyard/release.py): restarts and watchdog starts retarget python/src/cwd, a daemon from another checkout hands over after its first tick, the watchdog task runs the run copy; AB_RELEASE=off in tests (`0594f01`)
- docs/daemon.md: orphan_replies returns the answer to the asking card (R3865), not a forward card (`67a724e`)
- live pid tests start the base interpreter: a Windows venv python.exe is a launcher whose child (another pid) writes the record (`746ee8e`)
- README: ab and brickyard are one CLI; developing brickyard while it runs (run copy in [release], ab ship, merged is not live, urgent fixes) (`8c88b40`)
- ab ship (publish the run copy's mirror, fast-forward the run copy, reinstall when pyproject.toml changed; the daemons restart themselves); restart waits naming a dev sha are checked through the run copy's 'Sync with upstream <sha>' (loaded.upstream_of / commit_loaded) (`6044ca2`)
- the run copy's venv gets the test extras (ab ship reinstalls with [test]; the merge queue runs the suite with the daemon's Python); a suite run that fails with 'No module named pytest' says the branch is not at fault (`ec57d45`)
- tools/rename_knowledge.py, the one-time rewrite of the old project name in every family's knowledge/ and skills/ (anchor prefix, paths, module names; as_of moved past the rename commit where no counted commit came before it; pairings it renews marked seen) (`19b16a2`)
- start-sort-change: drop the repeated 'technical choices included: decide ... write the choice and why' half-sentence (the user preference sentence says it; R6099 one rule one place) (`0906841`)
- merge queue checks failed tests on base first; base/env broken -> one item, branches wait (`5135884`)
- console folds: open state in one table (FOLD) drawn into the html; drop the never-remove-open morph rule; keys for result blocks, fixed ids for thread messages (`318f2eb`)
- tests pinned on the old morph rule / notice details now check the fold() form (`5f41e6b`)
- Plan checklist: refill against the thread, after only for what cannot start without it, dropped as id: why (`91f75bd`)
- every card a worker takes carries modify; delete start-sort-self (`043d8e7`)
- test_userprefs asserts start-sort-change wording now that start-sort-self is gone (R8894) (`05b32f1`)
- widen the at-once bound in test_poke_during_follow_up_tick_wakes_before_interval (flaked at 63ms under full suite) (`de623a6`)
- children/child: waits count a child awaiting merge or merge failed as not finished (`20eabf8`)

### 2026-12-05 (GitHub `b7b6e54` → `ee7f626`; 60 commits, 262 files, +8262 / −3442 lines)
- started_idle docstring says why no tick between release and the action (from knowledge daemon-tests-idle-instance-needs-a-claim) (`8f612f0`)
- an image with no text can be sent as a New task or a Quote (`8359062`)
- add claude-opus-4-6 to the Claude adapter model list (`fa198a5`)
- successor starts like a fresh claim: reclaim prints each card with Thread so far; no full plan/progress read, inbox without --all; rotate hand-off carries what no card says (`ca17f85`)
- ab done / wait --result-file: hand the result in from a file so a shell cannot eat code blocks, backticks or $ (`fc5492b`)
- a cancelled question to the user releases its --after cards; ab cancel lists cards a cancelled task still holds (R7525 = A) (`2d42692`)
- denied skill carries the classifier's refusal reason instead of 'nobody can approve'; Reflect merges two sentences on one thing, alike or opposite (`5665ae4`)
- keep vendor names out of core (turnaudit comment) (`8a0b0ae`)
- delete the Clarify Playbook; add Discuss only (third card setting) (`2b7131d`)
- deleting a family also cleans what it left outside its folder (`a3a2abc`)
- show an instance working through its own background jobs as background, not idle (`9fa69cb`)
- docs/ui.md carries the console English-only / no explanatory paragraph rule (moved from knowledge console-english-only) (`a74430a`)
- background jobs left running at turn end show as background at once, not idle (`e0c1bb5`)
- console binds its port without SO_REUSEADDR on Windows so a duplicate console fails instead of sharing it (`3992e66`)
- turn gate parses pytest names from CRLF (Windows) output (`049881c`)
- --basis field; Thread so far walks the Quote chain only, no round folding (`5260977`)
- test_daemon follows the reworded ab show step (`a0187f4`)
- vertex runtime retries a turn file caught mid-replace on Windows (flaky DeepSeek test) (`100db68`)
- console shows a result's basis in its own fold, out of details (`fe7761c`)
- renamed public mirror target for ab publish, name-neutral brief baseline (`5ca7ec1`)
- publish hint says --recheck, not --resume, for an upload waiting on its merge (`2186d03`)
- basis field rule: first rounds write their facts too (none only for no fact), premises not steps, no card-internal refs like 'given 1'; brief length limits up by 170 (`95bd161`)
- drop functions only tests still called after their feature changed (first_sentence after R7936, reflect wrappers after R4844, kind_dirs, modifyguard.git_root, hook topic_of); tests use manual_body/post_manual (`3df09dd`)
- console: Changes/Model/Effort selects look alike (small, first option Default), reset to Default after Submit/Quote, no remembered pick (`8aca874`)
- remove 8 unused names vulture found (post_wiki_request, FamilyCounts.needs_you, PLAN/DESIGN/MERGE_RULE, VIOLATIONS, NODE_RE, SYSTEM_OPS, codemap.symbol_block) (`3474a2a`)
- ack_answers also reads answers handed to the item (after-child), so the asker's children wait settles (`e654248`)
- eta check card only for stuck; slow keeps only the console info alert (R8215) (`849e8b4`)
- plan-file rules kept in one place each; daemon-flush stale_if made checkable (R8222) (`edf7c42`)
- a refused kind with a granted form (incl. the runtime's own abx.py rule) gets no denied-skill line (R8214 A) (`819f80b`)
- knowledge staleness re-stamps an entry itself when the commits since as_of touch none of the names it mentions (R8218 option A) (`362d612`)
- one test for whether the user's answer was taken (board_text.answer_taken, delivered_to first) (`73829b7`)
- instance status (working/background/waiting/idle/ended) worked out only by the daemon; console and daemon status show it (`23c9dae`)
- per-member tokens for remote console requests + per-family coordinator address (`216c163`)
- Plan setting (was Discuss only): Quote of a Plan starts on Plan; the authorized round that Quotes a plan posts its numbered items as child cards (`482a7cd`)
- delivered, awaiting merge is a stage of the card: ab done --after-merge, daemon marks merged/failed and posts the step; wait --resume on merges: refused (`f5b5e7d`)
- remove the Wiki playbook, the console's Wiki button/drawer and /api/wiki, ab plan wiki, a Playbook's page: file, and the wiki layer in docs, reflect and start-sort rules (`3f23eed`)
- drop /api/wiki from the remote-member GET allowlist (R8369 added it on master; R8245 removed the endpoint) (`e540e95`)
- remove the Wiki playbook, the console's Wiki button/drawer and /api/wiki, ab plan wiki, a Playbook's page: file, and the wiki layer in docs, reflect and start-sort rules (`6973c57`)
- ab wait refuses a wait already met that would resume (two instances on one card) (`eee49e9`)
- test_resident stop test polls for the killed child instead of asserting right after stop() returns (`0d9569d`)
- precheck timeout with no failure seen lets ab done through (not recorded as a pass); the merge queue's full suite decides (R8424) (`722337a`)
- release a half-removed worktree folder (files left, no .git, git no longer lists it) when its branch is in base; retry it, and give records given up on one more round (`2c140f0`)
- member /api/state is cut from the owner's cached state (per-member ETag, 304) instead of a rebuild per poll (`ec508a2`)
- --result line says the body holds only what no other field does; own conclusion/basis/to-do list not retold (R8577 item 6) (`fde0e89`)
- start-sort-discuss: a Plan card fills the --checklist field (R8584) instead of ending --result with a numbered list; earlier items still valid are copied with their ids, a left-out one goes on the dropped: line with where it went (R8573-5) (`554802a`)
- ab done/wait take a --checklist field (R8573-1): a Plan card must fill it, one item per line '<id> | what | where | why | when done [| after <ids>]' plus a 'dropped:' line; malformed lists are refused naming the item; stored on the round and in the details block (`ceb90d7`)
- Thread so far carries the latest --checklist on the Quote chain whole (R8573-3); the authorized round's split note reads it, old cards without one still read the quoted result's end (`ca867b1`)
- console shows a Plan card's checklist field (R8584) as an open block of its own under the conclusion: a table item | from (the card it comes from) | what | where | why | done when | after, the dropped line under it; only the latest round's list; it leaves the details fold (`a0601f3`)
- ab done/wait refuse a --result that opens by retelling the conclusion (most word pairs shared, or its verdict repeated as R8565 did) or lists the --checklist items again (R8577 item 7) (`b90ab87`)
- ab done/wait refuse a --checklist that leaves out items of the nearest list it builds on (own given rounds, then the Quote chain via R8587's latest_checklist): each id copied or named on the dropped: line (R8573-2) (`8fa5cb2`)
- show 'by <member>' on cards a member sent (task card head, card drawer) (`da451ae`)
- console Cooperate API (R8635-1): fixed public address, owner enable/disable/regen 8-char code, approve/reject/revoke, no-token join apply (code, name, credential; <=20 pending) and one-time token claim; Funnel state read-only (`4841da5`)
- Join button beside the family buttons (R8635-3): the applicant's console sends code + name + its own credential to the host's public address, asks every 15 s until decided, stores the token on approval (coordinator join) and shows Open shared board (link with #token=); refused / gone / lost shown as a chip with the reason (`c6ba92b`)
- console Cooperate section in the settings drawer (R8635-2): share switch, code Copy/New code, join requests Approve/Reject, approved-not-collected list, members Revoke (confirm), Tailscale Funnel state and the command to type; red dot + toast on the settings button while requests wait (/api/state cooperate {enabled, pending}, cut from a member's state); hidden on a member-token page; docs/ui.md Members -> Cooperate (`c55c51c`)
- fold the result checklist block by default (drop <details open>) (`a9e5cd1`)
- rename the project to brickyard (package, imports, texts, env var, config dir, pyproject section, brickyard command) (`4cdc4f0`)
- keep the vendor name out of the core package's legacy module docstring (`0c9ab05`)
- mirror exclude (paths left out of the public copy) and allow (files the forbid scan skips) for the old-name compat code (`42e3943`)
- tools/rename_switch.py, the one-time switch to the new name on this machine (stop daemons and console, move code and plans folders, rewrite routing fields and paths, rename the private GitHub repo, restart); dry run by default (`3891055`)
- ab merge drop; a cancelled repair card drops its failed merge (`ee7f626`)

### 2026-12-01 (GitHub `af22248` → `e4c25b5`; 41 commits, 98 files, +3946 / −1608 lines)
- publish rule and help: unmerged commit means ab wait --on merges:1 --resume (`de79951`)
- ab post holds once a question nearly the same as one still standing for the same card (yhmud R988/R997); ab done holds once an unauthorized card whose user pick granted nothing (yhmud R877->R874) (`6f0ae23`)
- morph keeps the focused node's children only for form fields, so a clicked button's text updates (`43dc489`)
- drop the 10-minute time checkpoint (AB_CHECKPOINT_S/AB_TURN_T); keep only the 150k-token one (R6495: 0 mid-task splits from it in 3 days) (`3e30e0e`)
- reconcile posts a knowledge review of more than 8 stale entries as several cards (grouped by anchor), so workers review them in parallel (`3026229`)
- bundle gate also catches '…；另外/；同时 <another thing>' next to an 'only part, leave the rest' option (`2c65fc1`)
- knowledge lint: tool: anchors need watch or expires; watch values need a <repo>: prefix (`8ed9cc5`)
- a resumed card's result = what the user already read (given) + what is new, each once (R6617 B) (`d38a636`)
- console given hint in English (static files are English only) (`f370406`)
- knowledge/archive/ — archived entries out of every live path; ab plan knowledge find|list --archive (`c1ccd70`)
- ConsoleRestartLiveTest tearDown waits for killed consoles to exit and retries the temp-dir delete (Windows WinError 32 on console.log) (`d7d180e`)
- compare before writing knowledge: ab plan knowledge near lists the 1-3 closest entries (merge / new / none); brief step 7 and the write step say only what a later worker needs, none is normal; done's knowledge refusal shows the nearest entries (`a78e364`)
- test_briefs_flush expects the near pointer in the brief (`ed16d98`)
- (auto) changes left uncommitted at ab done (check on R6694: 20m vs eta 10m, stuck) (`c2d0b4e`)
- reconcile posts small knowledge-condense cards per topic while idle (policy knowledge_condense, 2h cooldown, 3/day) (`659ba91`)
- turnaudit parallel counts serial lookups (lone independent lookups sent one by one) and splits rows by model or by a text in the start brief; --since/--until windows (`4acc7d6`)
- knowledge review flags unused entries as archive candidates (listed on 3+ items in 30 days, opened by none; transcripts cached per file, 8 s budget per review) and asks of every entry whether it is worth keeping, archive = git mv into knowledge/archive/; ab plan knowledge audit --unused (`b01f47c`)
- claude_code briefs say again to send independent tool calls in one message (start-parallel, if: parallel; runtimes with parallel_calls only, R6750); the no-re-Read half stays out (`7c144ad`)
- console shows the title of a card a result names beside its id (app.js refTitles, called from resMd; once per id, not the result's own card, not in code; GET /api/titles?ids= gives titles of any card, archived too; the page asks unknown ids in one batch and redraws) (`e8f17b8`)
- a result is handed in as fields: ab done / ab wait take --result (what the user reads) and --sources / --changes / --recheck / --knowledge, stored as a [details] block under the answer; on a plan family's board --result is refused when it holds records (labelled lines, file / function names, commit ids); what goes in each field is the start skill start-fields (last section of the brief, and the one line printed when that field is refused); the console folds the block (`8eb8ee5`)
- Reflect card is a review in the order delete, merge, add (R6889 A); title says so (`a458ecc`)
- Clarify only notes a settled change during the interview and posts its task cards, one per change, when it ends (`7cef403`)
- one-line --conclusion field; other cards show only it (Thread so far, child result note, console rows) (`8210edd`)
- bundle gate also sees 两部分都做, ，并且/并把 + only-part option, A，并再加 (`b3e1383`)
- Clarify keeps its round notes and to-change lines in {plan}/_scratch/clarify-<id>.md, deleted when it ends, not in task_plan.md (`7dcfab6`)
- console result: details beside more, not inside it (R7061 A) (`24e8ce2`)
- bundle gate back to the one shape 'another option plus more'; the all/only-part readings of R6056-R7040 removed (R7094 A) (`0cfee90`)
- answer box gets Allow changes; a picked option no longer authorizes (R7096 A) (`fd162a8`)
- modify guard test expects the Allow changes wording (`d9d2313`)
- watch-prefix lint hint names the entry's own repo, not brickyard (`94db03a`)
- no time counts and no slow/stuck check card while a claim's instance is held by the plan usage limit; time restarts at the resume (`bc8182a`)
- remove the subagent gate (first sub-agent call held back once) and the gate: key (`8a558d7`)
- remove stop_handoff and the daemon-pause hand-off message; a paused instance's cards go back to the queue (`633d8a5`)
- console queue age counts from the last time a card went (back) to open (queued_t), not from its post (`76f1706`)
- merge queue regenerates conflicting generated files (brief baseline) on rebase (`dbd4707`)
- merge value-knowledge-step and value-knowledge-pointer into value-knowledge; the steps stay only in skill knowledge (`5059ef7`)
- no instance without an item to claim; drop the preclaim switch, start-inbox and start-claim's own claim step (`659b8f1`)
- docs/daemon.md settings table generated from daemon/policy.py; test fails when they differ (`89161bd`)
- keep vendor names out of the core policy text (memory_snapshot_root row) (`2406517`)
- policydoc keeps docs/daemon.md's own line ending (CRLF under core.autocrlf), so the table test passes on a fresh checkout (`cc336f6`)
- warn when a worktrees key names no workload (daemon notice once, console Code row warning) (`e4c25b5`)

### 2026-11-29 (GitHub `10d95aa` → `b410b92`; 19 commits, 37 files, +27945 / −818 lines)
- commit/recheck hook fires only on a real git commit outside the plan folder (#1; not on knowledge commits or a text naming git commit) (`d59da21`)
- Thread so far leaves out a Playbook card's rules, keeps its typed topic and result (#2) (`91b52ec`)
- a runtime with the action rules hook gets no Just-in-time skill list at start (#3, R6328 A) (`a374519`)
- the daemon's note on a Clarify answer names the card's step instead of retelling it (#4) (`0c21ff0`)
- start-live no longer lists every wait condition; the skill of that moment names it (#5) (`26e6bd1`)
- start-claim drops the pre-claimed item's do-not list the item title and start-end-turn already say (#7) (`3bec648`)
- drop the start skill start-playbooks, the Playbook line in every brief (#8, R6329 A) (`460887c`)
- start-code drops the bracket on knowledge entries the file knowledge hook says itself (#9) (`f2cf9a6`)
- start-worktree keeps only 'Do not merge: the merge queue does'; tests and the full suite are the commit skill's (#10) (`98375d3`)
- sort steps drop the sources-line bracket; ab done --qa's refusal says how (#11) (`2707d7a`)
- sort steps drop 'unsure: decide yourself and write the reason', the user's preference sentence says it (#12) (`4bc83d1`)
- start-split no longer says how to wait for the parts; ab post prints it (#13) (`e0d3088`)
- sort steps say ab post prints how to wait instead of --on user, which jit/ask says otherwise (#14) (`698b0ad`)
- daemon tests follow start-claim's shorter text (#7) (`e05c8b0`)
- the file knowledge hook does not name again the entries the start brief listed (#15) (`00cbc4d`)
- keep vendor names out of the hooks fact's text (#3) (`8e4eb34`)
- denied skill patterns match the program run and its first word after options, not words inside arguments (R6366 A) (`869b4a8`)
- daemon closes a still-open stuck_stop question once the checked item is done or claimed by another instance (`3c226ad`)
- README opens with the research writeup (state of the art, idea, feasibility, preliminary prototype data, references); figures in docs/figures; usage sections kept (R6448 B) (`b410b92`)

### 2026-11-29 (GitHub `87501f8` → `0f8d368`; 14 commits, 36 files, +1707 / −1186 lines)
- an instance that handed off may not claim or renew any more (`15b44ff`)
- Clarify writes a recommended answer only for a choice with grounds (R5733) (`d6cc2fe`)
- fold earlier Clarify Q&A rounds to one line each (round n · you: "first 60 chars…") (`f2290b5`)
- a parentless worker card's result is noted on the user task its links reach; Clarify task cards --ref the Q&A card (`967142c`)
- do not note a parentless question to the user onto its task; compact test refs a gone card (`0dc65bf`)
- one delivery path for a closed card's result (_deliver_result) (`e2983d6`)
- Mark read folds the card as it moves to Done (`df64d4e`)
- bundle gate also catches 'all of them' options next to an 'only part' option (`1389eca`)
- permission denials: no question card; the daemon writes the kind and the way instead into the family's skills/jit/denied/RULE.md (`a97da4e`)
- a Stop answer on the eta checker's question makes the daemon stop that instance (`3b1ca48`)
- instances drop the commit attribution reminder and the statusline-setup, Plan sub-agents (`ded2de2`)
- Claude runtime brief drops what CC's system prompt already says (start-parallel; irreversible bracket shortened) (`ab77170`)
- keep vendor names out of core comments (`1f9f127`)
- drop generic coding habits from the shared brief for every runtime (start-parallel gone, irreversible bracket shortened; vertex BASE_SYSTEM asks before hard-to-reverse actions) (`0f8d368`)

### 2026-11-27 (GitHub `974bc84` → `5106553`; 65 commits, 174 files, +6362 / −7370 lines)
- Quote button says Quote; per-task effort select next to every model select (default medium, falls back) (`8dd1dd4`)
- test_console_ux expects effort in the quote payload (`1a444fb`)
- rename lines split on the ASCII -> when present (an old label may hold a →) (`2e20c89`)
- lay out a card's earlier rounds at claim (refs + parent, full ask + result, ~40k-token budget) (`02433fd`)
- recheck conclusion also noted on the user's own card up the parent chain (R4298 A) (`6c61025`)
- start rules go into the system prompt (shared 1-hour cache), item/worktree stay the first message (`507d063`)
- a Quote of a just-finished card goes to the warm session (policy quote_resume_hot) (`cc35d91`)
- a Quote does not go to a warm session whose rules or given moment skills changed since (`1bb6efb`)
- file hook names symbol-anchored and watching entries only when they match the task (`bc15268`)
- allow each instance to write knowledge/ of its own plan and family folders (`7e763f0`)
- the daemon counts the adapters/ files it imported as loaded code (`b39b65b`)
- follow-up questions hang on their task card; drop the held_by fallback (`ac40d09`)
- recheck rule judges by when the goal shows, not by whether it was tested; commit trigger matches only the commit subcommand (R4548 A) (`452dc90`)
- drop rotate_at_pct; vertex reports context_tokens (`53f16d4`)
- a rotation successor reads its own predecessor's hand-off (AB_PREDECESSOR), not the newest of all (`88b42cf`)
- one checkpoint said once (10 min, 150k tokens); remove ab eta and claim --eta (WIP: other tests left) (`54fa7c7`)
- tests for the checkpoint (said once per turn / per crossing; --checkpoint; AB_TURN_T, AB_CHECKPOINT_S; new brief baseline) (`fbc43a9`)
- drop --token-guard alias; README/daemon.md rotation at rotate_at_tokens (150k), not 85% (`bd063e2`)
- remove the coordination simulator (src/brickyard/sim) and its benchmark tooling (`b1a1d80`)
- power_state: never_ticked before paused, so a new all-paused family shows the hollow Not-started dot (`95ef544`)
- ab recheck cancel: withdraw a closed card's pending recheck, noting why and who on the card (`ba1dd4a`)
- hide console window of every helper subprocess (CREATE_NO_WINDOW) (`67a09ef`)
- family picker (top-left ab menu) lists most recently used family first (`5b7a0e6`)
- Code/Reference (worktrees, code_repos) read from the global policy file only (`fd1c33e`)
- authorize a card only when every question of its round is answered by a picked option; --on user waits for all (`124bb9c`)
- remove the per-family policy.json (user answer R4822=A) (`8e43c10`)
- skills in three folders (jit / principle / manual); manual skills = a button that posts one card; Reflect and Wiki become manual skills in a Manual drawer (`8fa46cf`)
- Manual is a dropdown under its button; each manual skill opens one generic page (RULE.md page: = the file it keeps) (`6f808b4`)
- test_console_ux: the skill page's morph replaces the wiki drawer's (`6e9ba32`)
- family picker sorts by newest real board event, not file mtime (daemon notices ignored; user answer R4944=A) (`9d6a4ad`)
- I4962: an answer a card still waits on is not 'acted on' because a sibling result names it (`3347a65`)
- eta alert names its daemon check card and verdict; progressing -> one grey line, not counted (R4978=A) (`49ad60c`)
- rename manual skills to Playbooks; start brief says what a Playbook is (user answer R5003=C) (`2bc8b2f`)
- keep vendor names out of core comments (`f4b3200`)
- add Clarify Playbook (Socratic one-question-per-card interview for a family's goal) (`bfddea0`)
- ui: remove the header 'Card id' box (`2253616`)
- count actionrules RULE.md files as loaded by a process (restart detection) (`4878a0f`)
- Clarify takes a topic, acts on typed answers, options only for fixed choices (`f900f36`)
- remove the GitHub PR review feature entirely (pr_watch, prreview.py, ab pr, pr-review skill) (`1333111`)
- ask/reflect skills: one question card per independent candidate, same-place candidates together (`4c252f2`)
- Clarify: a typed answer is not an authorization; a settled change goes out as a one-option card, every round ends with a card (`8f4acaa`)
- remove the work wake and the four wake.* switches (`a7669ae`)
- resident and turn-audit tests wake the holder by a user note, not by new work (`fcf5852`)
- remove the worker_one_task switch: one task per instance is fixed (`97acb6d`)
- keep the idle-pause test on an instance the daemon did not start (`25d4ddc`)
- test_operator: idle instances hold an item over their first turn's end (one task per instance is fixed since R5253) (`231b89a`)
- one rule for where a record shows (board_text.host_tasks) and whether an answer was taken (answer_taken) (`ec8eeb5`)
- Clarify asks on one clarify-qa card (one End option + typed answers, ab reask per round); it authorizes nothing (`3e6d759`)
- policy panel group and docs say Playbooks, not Manual (`4f3c28f`)
- every console card gets an Expand/Collapse toggle; non-done cards start open (R5381 A) (`cb7cafd`)
- de-flake two timing tests the loaded merge-queue suite broke (`a5fd335`)
- all task cards start folded in every column; drop S.closedCards (`12ba866`)
- retry a failed worktree removal; drop the empty folder Windows leaves behind (`17c8fb6`)
- a cancelled question card no longer shows its cancel reason as 'you · answer' (`c0ac523`)
- long-lived daemon/console never run inside a linked worktree (`40a2c16`)
- knowledge audit finds daemon instances whose first message is the item (R4334) and honors --since offsets (`d97bd23`)
- ab post holds an instance's first question to the user once, with the card-writing rules (`18c6ef0`)
- knowledge audit --hook-cost: unlisted entries the file hook's bar hid, and what a lower bar adds (`c7d1c05`)
- knowledge hints score a Quote's quoted card, not its R4233 link boilerplate; audit reports per-item precision and replays the strong list (`7b1e6a4`)
- question cards are refused only when an option bundles another one (`074fb78`)
- knowledge audit counts the Grep tool and splits consulted reads from write-back (`b815f92`)
- session rows: no turn 1 (start), no daemon: note, show model · effort (`76c76b4`)
- session row shows the full model name (ui stays vendor-neutral) (`1d097c2`)
- answers go to the card a question names, lost hand-overs are routed again, Quote drops manual: types (`b49c071`)
- ask-user example option A: prefer deleting or fixing at the source over adding (`5106553`)

### 2026-11-26 (GitHub `df34030` → `55e73c0`; 16 commits, 52 files, +2272 / −2876 lines)
- user answers go back to the asking card; no forward items; reopen a done card; option on a --parent question authorizes it (R3877) (`6d240b5`)
- modify guard keeps only a Code blocklist (Data / data_dirs removed); console warns when output sits in a Code repo (`59689be`)
- rename card kind change -> changed and intent change -> do (R3954 C) (`026b23e`)
- modify guard blocklist covers every family's Code, skills/wiki.md/policy.json and the global policy; wider git deny for Bash and PowerShell (`752c6e9`)
- action-rules hook matcher also takes the tools a family skill's trigger names (WebSearch/WebFetch for the brickyard family's research skill) (`6d66e73`)
- question_owner(q) - one 'whose question is this' for _askers, asker/orphan_replies, hand_after_items (`14508d4`)
- knowstale: no pair scoring while a knowledge review is open or cooling down; cross_pairs back-scores each code entry once (`b58224b`)
- remove the intent mechanism (--intent, the item field, intent start skills, console badge) (`198cd34`)
- Reference (code_repos) read-only for every instance: hook refuses writes, git-write verbs denied; clone/fetch/pull/whole delete open (R4099=A) (`6e8ca88`)
- knowledge entries in every family that still use a name brickyard renamed are marked stale (`91a0692`)
- knowledge rule names the rename: staleness (`de045bd`)
- console shows cross-family post-backs and recheck conclusions in the task thread (`98ea779`)
- cross-family cards are written modify:yes (user's answer R4168) (`44c654a`)
- console card drawer - open any card by id; card ids in agent text are links (`044c583`)
- console - a notice/report to you that names none of your tasks is an info row in Waiting on you (`b21b41e`)
- Quote no longer marks the quoted card read (R4203 answer A) (`55e73c0`)

### 2026-11-25 (GitHub `beb420f` → `48afb83`; 35 commits, 83 files, +5668 / −1352 lines)
- README changelog section for the 225f66b -> beb420f upload (`d84d1a4`)
- wiki refresh reads Just-in-time skills then knowledge/, not every done item (`07ddc7b`)
- family picker as a custom dropdown with power state + Needs-you pill; Manage behind a gear icon (`1ec033a`)
- family picker: drop the state word (dot only, word as tooltip); New/Rename/Delete as icon buttons beside the picker instead of a gear menu (`6b95129`)
- cancelling a task mid-work stops its turn and holds its branch out of the merge queue (`dd75962`)
- mcp-gateway example config says to leave state_file out (shared file blanks the console box); tool-name example no longer zotero (`57ab3b8`)
- drop ab plan adopt's manual-mode note once a workload is the daemon's (`c78724b`)
- mcp-gateway README no longer names zotero as a backend example (`70f5d09`)
- slow ticks: knowledge staleness check no longer recomputes every entry per merge; slow-tick line names steps; merge_secs poll/total by real clock (`a1df1a5`)
- note a cross-family card's result back on the card it was posted for (`17375a5`)
- list ab proc add --keep processes once, in the workload's long-running block, not also in Monitors (`287f1d0`)
- a non-user note on a finished card makes it unread for the user again (`ae89f2a`)
- name the knowledge entries on a code file when an instance reads/edits it (file_knowledge hook) (`2d13dfb`)
- start brief lists weaker knowledge matches over an absolute score bar; ab plan knowledge list (`06172a4`)
- code comments point to repo docs, not the plan's knowledge/ (`f884883`)
- ab plan knowledge audit: did instances open the knowledge entries the brief / file hook listed (precision, recall, replay of thresholds) (`5351188`)
- drop daemon activity drawer and per-session last daemon actions from the sessions column (`fed3c69`)
- family-only skills live in <family dir>/skills/, not in the product package (`a843cc9`)
- recheck card is a child of the card it checks; its conclusion goes back there and makes it unread (`59674cd`)
- console instance row: one cost figure instead of today+total; ctx tooltip (`7b6d719`)
- knowstale: after a merge look only at new commits, skip plain-watch-only moves, memoize git show; time knowledge apart in slow-tick line (`429ad04`)
- item field modify (may the task change what its family maintains), inherited by worker posts; console grant action (`2b0ffa4`)
- an item that is not authorized (modify: no) starts without a worktree; once granted a successor with one goes on; brief fact modify (`42755a1`)
- console: Allow changes switch replaces the intent dropdown (New task, Quote); modify badge; Authorize changes button on results, live tasks and questions (`337610e`)
- modify guard: file writes of an instance whose item is not authorized to modify are refused outside the family's data folders (policy data_dirs, settings drawer), knowledge/, _scratch/ and the board; repo-changing git rules dropped for it (`cb92c28`)
- modifyguard docstring names no vendor path (core stays vendor-free) (`d08e821`)
- ab publish writes this upload's CHANGELOG.md section and pushes it with the code; changelog moves from README to CHANGELOG.md (`d2195c9`)
- items a hand-off released for the daemon's own successor are not backlog: no scale start, no preclaim, no hand-off brief for a scale start (`59eeb97`)
- tests and docs for unauthorized starts (no worktree, grant -> successor with one), brief fact modify, daemon/Reflect modify values (`a703ec5`)
- knowstale: cross_pairs only when entries change, one shared git log per HEAD move, one parse per file version, timing parts (`74790ab`)
- drop the Authorize changes button; a picked option authorizes, an empty Quote with Allow changes makes the proposal (`6fa30ac`)
- shorter unauthorized-step wording (brief length budget); brief baseline rewritten for it (`cd25bf0`)
- rename settings sections to Code / Data / Reference (who may write in brackets) (`e135edf`)
- an option on a follow-up question authorizes the task behind the earlier question (`7080644`)
- drop policy max_per_workload and pr_watch_to; fold each policy group in the settings drawer (`48afb83`)

### 2026-11-24 (GitHub `225f66b` → `beb420f`; 3 commits, 8 files, +565 / −42 lines)
MCP gateway (`tools/mcp-gateway`):
- On shutdown the gateway kills each backend's whole process tree, so no grandchild processes are left behind.
- New `--harvest` command writes a backend's tool manifest; Playwright now runs inside the gateway (started
  lazily, pinned 0.0.86, launched with node directly).
- Each gateway keeps its own state file (`~/.mcp-gateway/state/<pid>.json`, removed on clean exit); an explicit
  `state_file` / `MCP_GATEWAY_STATE` keeps the old single file. `--status` and the console settings page merge
  the live gateways: running count, union of backends, older gateways flagged, files of dead pids removed.

Docs: this Changelog was filled in for the uploads since `4a135ce` and gets a section per upload.

### 2026-11-23 – 2026-11-24 (GitHub `4a135ce` → `225f66b`; 82 commits, 145 files, +11611 / −6171 lines)
Went up in several pushes; the last one was `2d78d79` → `225f66b` (51 commits) on 2026-11-24.
Daemon and merge queue:
- The daemon wakes early instead of waiting a full interval: when a slot frees (done / wait / release /
  cancel / resolve, a resident turn ends), when an item is queued, when a merge train ends or a round or
  restart is due. Slow ticks are logged; merged rows log seconds per phase.
- `merges:<n>` waits count from the card's own branch merge (`merges:1` = it landed) and need a
  `--deadline` (`ab wait-deadline` fills it in for old ones). A card with a recheck gate closes at once; the
  recheck runs on as a daemon monitor and posts a new card if it fails.
- New `count:<board|actions>:<n>` wait gate (`--count-pattern`); the console shows "delivered · verifying x/n".
- One shared rule decides what a card waits on (`board.wait_gate` / `card_waits`); `ab wait` records the
  task's commits.
- One delivery record per user answer (`delivered_to` on the question), checked on every route; an answer
  given in the user's own words to an options question opens another round of discussion.
- Rewind reverts by program: a `git merge-tree` dry run, then the merge queue; a conflict is a warning with
  the lines, no agent redo.
- A restart wait whose commit was dropped goes back to open, and its parent card names it.

Briefs and rules:
- The start brief is made only of start skills (`actionrules/start-*/RULE.md`); `briefs.py` works out the
  values. The daemon's wake / rotate / pause texts and the token reminder are skills too. The skills in the
  package are for every family; one family's own skills live in its plan folder (`<family>/skills/<topic>/RULE.md`,
  R3438). Each says when it goes stale (`stale_if:`); Reflect checks each against `knowledge/`.
- Principles are gone; what they said and no skill did moved into skills. Codify review is gone; Reflect
  proposes only Just-in-time skills and may propose removing whole mechanisms. The brickyard family's
  whole-mechanism review is the `reflect-mechanisms` skill.
- New skills: `recheck` (a change whose effect shows only later), `subagent`, `split` (post the other parts
  first, then do your own; a step that needs what you just read stays yours), a continue-or-split checkpoint
  past the estimate (default eta 10 min).
- `ab done` / `ab wait` refuse a `--result` that only points to a note; `ab precheck` runs the start-brief
  tests when a `RULE.md` changed. Knowledge entries may be up to 6 KB.

Console:
- Task card reads as one timeline: sub-items at their post time, commits at the bottom in the card's font.
- The Queue card is gone: family counts sit on the Workload line, ready cards and what each card waits for
  are Monitors rows (fixed 1/3 | 2/3 columns), with the daemon's own reason when it does not start one.
- Questions show their full body; a child question reads "asked you" / "your answer".
- Settings: edit User preferences (`config.toml`); the Just-in-time skills row opens the source folder; the
  policy panel leaves out rows with no effect in this plan; the acceptance.md row and button are gone.
- Enter does not send on key repeat or right after IME input; each post records what sent it (shown in
  `ab show` and the card meta).
- Every item an instance posts folds into its task thread unless it is addressed to the user; a question
  box stays in the round it was asked in.
- Removed: the "AI-handled by type" line, the automatic wiki-refresh card, multi-workload routing
  guesswork (keyword scoring, model classifier), the `triage` item type.

Code layout: `board.py` split into `board_base` / `board_text` / `board_waits` / `board_options`, and
`ui/views.py` into `views_*.py` (both still re-export every name). The unused job channel is removed.

### 2026-11-23, last snapshot upload (GitHub `200484a` → `4a135ce`; 9 local commits, 27 files, +1362 / −61 lines)
- `brickyard.ui --launch` starts whatever is down and opens the console as an app window;
  `--make-shortcut` makes a Windows desktop shortcut for it.
- GitHub pull requests show up as cards on the board (the daemon watches them); `ab pr show/act` reads and
  acts on them.
- The console reloads itself when new front-end code is in and nothing is being typed (drafts are kept),
  and says "restarting" rather than "offline" while it restarts.
- Console settings: edit the plan's Goal line in place.
- `ab done --qa` on a plan family board needs a `来源:` / `sources:` line.
- An idle conversation gets a cold wake after 5 minutes instead of 55 (the prompt cache lasts 5 minutes).
- A refused POST to the console no longer resets the connection on Windows.

### 2026-11-23 (GitHub `65329d5` → `200484a`)
- A worker cut off by one account's plan limit no longer waits for that account's reset when another
  account has been selected: the daemon writes the hand-off and starts a successor in the same worktree
  under the selected account.
- This changelog; its `49e2e0d` → `1ae0b0d` section lists what was new apart from what was improved.

### 2026-11-23 02:18 (GitHub `1ae0b0d` → `65329d5`; 10 local commits, 31 files, +2995 / −133 lines)
New agent backends, all experimental and tested only against fake servers:
- **Codex CLI** (`adapters/codex`). Other backends' API keys are kept out of its environment; the options
  that widen its permissions (sandbox, network, config, extra args) are named in the adapter description.
- **DeepSeek** (`adapters/deepseek`, standard library only) and **Gemini with an API key**
  (`adapters/gemini`; the client now takes `auth=auto|vertex|api_key`). Provider keys are not passed to the
  agent's shell tool.
- **Vertex, Gemini and DeepSeek turns run in their own worker process**, so a turn survives a daemon
  restart. The daily budget and the request cap are now shared across processes (`llm.Budget`, `llm.Slots`).

Running next to an editor:
- Variables set by VS Code (`VSCODE_*`, its git askpass and editor, …) are no longer passed on to agents
  or to the daemon's detached processes; they pointed at helpers that die with the editor window.
- The Claude Code CLI is also found when it is only installed as the VS Code extension
  (`.vscode`, `.vscode-insiders`, `.vscode-server`).

Daemon:
- A user's answer that arrives on a forwarded item is handed back to the task that was waiting for it;
  before, that task could stay waiting.

Plan knowledge upkeep:
- An entry anchored to `path#symbol` is marked stale only when that symbol changes, not on any change to
  the file; `ab plan knowledge stale <plan>` shows the verdict per entry without writing anything.
- The knowledge review also pairs each user/environment/tool entry with the code entries on the same
  topic, to catch the two disagreeing; `ab plan knowledge pairs <plan>` lists the pairs.

Repository:
- GitHub Actions CI on Windows (`.github/workflows/ci.yml`).
- `.gitignore` covers `pip install -e` metadata, `build/`, `.venv/` and `.pytest_cache/`.

The backends, the editor fixes, the CI and the `.gitignore` lines were ported from fork pull request #1.

### 2026-11-23 01:23 (GitHub `49e2e0d` → `1ae0b0d`; 38 local commits, 70 files, +4457 / −1335 lines)
New:
- `console --window` opens the console as an app window (Edge/Chrome app mode); `--open` / `--window` on
  a console that is already running only opens it.
- **Policy panel** in the settings drawer: grouped rows with value, default and source; family or global
  scope; Save changed keys, Reset to inherit. A save goes through the same validation as loading the
  policy. `require_approval` is read-only there, because any local process can reach the console.
- **`ab publish <repo> --item <id>`**: the one way an instance uploads to a cloud remote. It checks the
  repo is one of the family's repos to change, the item was posted by the user, uploads the merged base
  without force, and scans for personal paths and the committer email first.
- **Repos to read**: a family can list repos its instances read but never commit in (`code_repos`).
- Two settings warnings: a knowledge anchor that names a repo nothing maps (also in `ab plan lint`), and
  a family without worktrees that lets instances commit in a shared checkout.
- The user's principles (`config.toml`) and the family's `## Principles` go into every start brief, in
  full.

Improved:
- **Console refresh.** A redraw patches only the nodes that changed (idiomorph 0.7.4, vendored as
  `static/idiomorph.js`) instead of replacing whole columns, so a text selection, a focused field or a
  held click survives it. `/api/state` answers with ETag/304 when nothing changed, the page polls every
  second, and the clock numbers (ages, time left) tick on the page.
- **Task thread folding.** Every daemon item folds to its head line; a board resume starts a new round,
  so earlier wait/resume runs fold; the Quote card shows up to 6 rounds, all folded except this task's
  ask.
- **Questions to the user.** A question hangs on the task of the worker that asked it, not on every task
  id its text cites; an answered question stops being a follow-up once the asker finishes that task.
- **Settings drawer.** The repo lists are named Repos to change / Repos to read and are two separate
  settings (as one setting, a read-only repo could be auto-committed in when its name matched a
  workload). The roster drops rows other panels already cover, there is one action-rules page for all
  families instead of a copy per family, and the anchor check is the same code `ab plan lint` runs.
- **Briefs and rules.** Action rules are one folder per topic (`actionrules/<topic>/RULE.md`) and the
  hook reads its triggers from those folders; the knowledge writing rules became the topic `knowledge`,
  and `docs/rules.md` says how to add a rule. The done step carries a closing check (result against each
  thing the item asked), the `plan` rules say where each kind of content belongs, and the `proc` rules
  ask first whether the work can run in parallel. Reflect proposes new principles for either layer (the
  user's or the family's). Removed the interactive-mode rules and what pointed at them
  (`rules_interactive.md`, `ab_inbox.py`, `INSTALL.md`, `INSTALL_handoff.md` and the interactive half of
  `handoff_hook.py`). Cards and docs named a command `ab log` that does not exist; they now say
  `ab list --state done`.
- **Accounts and models.** An account switch applies to new work only: every instance keeps the account
  it started with, and an instance that continues another one's item runs under that one's account,
  unless it was removed or is over its plan limit. When a first turn is refused for the model, the
  (account, model) pair is remembered for 6 hours, the item is given back, and the next instance starts
  with the default model; an idle instance left in that state is ended, checked on every daemon tick.
- **CLI and merge queue.** `ab post` refuses `--to` a workload of another plan family (and names the
  right board) and warns on a workload the spec does not list. A merge-conflict item names both sides
  (commits and items) and asks its taker to judge the kind of conflict first. `ab plan knowledge rules`
  also covers anchors, the stale check and `code_repos`.
