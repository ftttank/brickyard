The words board_options.py gives an instance. How this file is written: prompttext.py.

@@ option.form
class: interface
watch: [#parse_option]

option {spec}: want KEY|label|description

@@ option.none
class: interface
watch: [#option_answer]

{id} has no option {key}
