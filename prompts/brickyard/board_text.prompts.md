The words board_text.py gives an instance. How this file is written: prompttext.py. Each is the end of a sentence
that starts with the name of the field it is about.

@@ conclusion.empty
class: interface
watch: [#conclusion_problem]

is empty

@@ conclusion.lines
class: interface
watch: [#conclusion_problem]

has more than one line

@@ conclusion.long
class: interface
watch: [#conclusion_problem, #CONCLUSION_MAX]

is {size} characters long (at most {most})

@@ repeats.paragraph
class:
  - wish: the user reads the conclusion right above it; write only what it does not say
  - interface: the rest
watch: [#body_repeats_problem]

opens with a paragraph that says the conclusion again ("{start}"; {percent}% of the word pairs of the shorter of the two are in the other): the user reads the conclusion right above it; write only what it does not say

@@ repeats.verdict
class:
  - wish: the user reads the conclusion right above it; start with what it does not say
  - interface: the rest
watch: [#body_repeats_problem]

opens with the conclusion's verdict again ("{verdict}"): the user reads the conclusion right above it; start with what it does not say

@@ repeats.checklist
class:
  - wish: the user reads checklist too; say in explain only what it does not
  - interface: the rest
watch: [#body_repeats_problem]

lists the to-do items again ({lines} line(s), e.g. "{example}"): the user reads checklist too; say in explain only what it does not

@@ basis.empty
class: interface
watch: [#basis_problem]

is empty (no premise at all: write "none" and why)

@@ basis.long
class:
  - wish: only what this round adds or overturns
  - interface: the rest
watch: [#basis_problem, #BASIS_MAX]

is {size} characters long (at most {most}: only what this round adds or overturns)
