The words userprefs.py gives an instance. How this file is written: prompttext.py.

@@ ask.scope
class: wish
watch: [#ask_texts, #ask_user_text]

it changes the goal or scope

@@ ask.permissions
class: wish
watch: [#ask_texts, #ask_user_text]

widens permissions or touches hooks / home config

@@ ask.irreversible
class: wish
watch: [#ask_texts, #ask_user_text]

is irreversible (deleting data or history, publishing, sending)

@@ ask.money
class: wish
watch: [#ask_texts, #ask_user_text]

spends money

@@ ask.nothing
class: wish
watch: [#ask_user_text, brickyard:src/brickyard/daemon/briefs.py#needs_user_text]

nothing on the user's own list: decide everything yourself and write the reason, except what a family policy named right after this keeps for the user

@@ language.item
class: wish
watch: [#language_text]

write results and questions in the item's language, whatever the language of the material

@@ language.fixed
class: wish
watch: [#language_text]

write results and questions in {language}, whatever the language of the material

@@ explain.file
class: wish
watch: [#explain_text]

longer explanations and summaries may go in a file; name it in explain

@@ explain.result
class: wish
watch: [#explain_text]

explanations and summaries go in explain, not in a new .md file, unless a file is asked for
