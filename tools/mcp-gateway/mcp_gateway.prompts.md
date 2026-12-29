The words mcp_gateway.py gives a session. How this file is written: src/brickyard/prompttext.py.

@@ probe.late
class: interface
watch: [#Backend._probe]

not ready within {seconds} s. {hint}

@@ none
class: interface
watch: [#Gateway._instructions, #Gateway._meta_tools]

none

@@ instructions
class: interface
watch: [#Gateway._instructions]

This gateway fronts {tools} tools on {backends} backends; they are NOT listed one by one. Backends: {names}. Find a tool with search_tools (or list_backends), read its parameters with describe_tool, then run it with call_tool using the full name <backend>__<tool>.

@@ backend.examples
class: interface
watch: [#Gateway._backend_line]

e.g. {names}{if more}, ...{end}

@@ backend.line
class: interface
watch: [#Gateway._backend_line]

{name} ({tools} tools): {desc}

@@ list_backends
class: interface
watch: [#Gateway._meta_tools, #Gateway._handle_meta]

List the backends behind this gateway ({backends}) with a one-line summary and tool count each.

@@ search_tools
class: interface
watch: [#Gateway._meta_tools, #Gateway._search]

Search the gateway's tools by keyword (matched in tool names and descriptions). Returns full tool names with a one-line description. Give only `backend` to list every tool of that backend.

@@ search_tools.query
class: interface
watch: [#Gateway._meta_tools, #Gateway._search]

space-separated keywords

@@ search_tools.backend
class: interface
watch: [#Gateway._meta_tools, #Gateway._search]

restrict to one backend

@@ search_tools.limit
class: interface
watch: [#Gateway._meta_tools, #Gateway._search]

max results (default {limit})

@@ describe_tool
class: interface
watch: [#Gateway._meta_tools, #Gateway._describe]

Show the full description and input schema of one or more gateway tools, by full name <backend>__<tool>.

@@ describe_tool.tool
class: interface
watch: [#Gateway._meta_tools, #Gateway._describe]

full tool name, e.g. playwright__browser_navigate

@@ describe_tool.tools
class: interface
watch: [#Gateway._meta_tools, #Gateway._describe]

several full tool names at once

@@ call_tool
class: interface
watch: [#Gateway._meta_tools, #Gateway._handle_meta]

Call a gateway tool by full name <backend>__<tool> with its arguments (see describe_tool).

@@ call_tool.tool
class: interface
watch: [#Gateway._meta_tools, #Gateway._handle_meta]

full tool name

@@ call_tool.arguments
class: interface
watch: [#Gateway._meta_tools, #Gateway._handle_meta]

the tool's own arguments

@@ unknown-tool.near
class: interface
watch: [#Gateway._unknown]

{_}Did you mean: {names}?

@@ unknown-tool.search
class: interface
watch: [#Gateway._unknown]

{_}Use search_tools.

@@ unknown-tool
class: interface
watch: [#Gateway._unknown]

unknown tool: {tool}.{hint}

@@ search.unknown-backend
class: interface
watch: [#Gateway._search]

unknown backend: {backend}. Backends: {backends}

@@ search.nothing-given
class: interface
watch: [#Gateway._search]

give `query` keywords and/or a `backend`. Backends: {backends}

@@ search.no-match
class: interface
watch: [#Gateway._search]

no tool matches {query}. Try other keywords or list_backends.

@@ search.more
class: interface
watch: [#Gateway._search]

({more} more; narrow the query or raise `limit`)

@@ describe.nothing-given
class: interface
watch: [#Gateway._describe]

give `tool` (a full name <backend>__<tool>)

@@ meta.no-backends
class: interface
watch: [#Gateway._handle_meta]

no backends configured

@@ meta.arguments
class: interface
watch: [#Gateway._handle_meta]

`arguments` must be an object

@@ call.unknown-tool
class: interface
watch: [#Gateway._handle_tools_call]

unknown tool: {tool}

@@ call.failed
class: interface
watch: [#Gateway._handle_tools_call, #Backend.call_tool]

backend {name} failed: {why}

@@ call.backend-error
class: interface
watch: [#Gateway._handle_tools_call]

backend error

@@ method-not-found
class: interface
watch: [#Gateway.handle]

method not found: {method}

@@ backend.closed
class: interface
watch: [#Backend._read_until, #Gateway._handle_tools_call]

backend {name} closed its output (dead)

@@ backend.no-list
class: interface
watch: [#Backend.list_tools]

tools/list failed: {why}
