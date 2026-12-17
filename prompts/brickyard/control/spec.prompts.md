The words spec.py gives an instance (the Spec problems of dashboard.md). How this file is written: prompttext.py.

@@ no-table
class: interface
watch: [#parse_spec, #_table_rows, brickyard:src/brickyard/control/dashboard.py#render]

`## Workloads` heading has no table under it

@@ no-column
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

Workloads table has no `Workload` column

@@ row
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

Workloads row {n} ({name})

@@ row.duplicate
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

{where}: duplicate workload; row ignored

@@ row.kind
class: interface
watch: [#parse_spec, #KINDS, brickyard:src/brickyard/control/dashboard.py#render]

{where}: kind {kind} not one of {kinds}; using long

@@ row.executor
class: interface
watch: [#parse_spec, #EXECUTORS, brickyard:src/brickyard/control/dashboard.py#render]

{where}: executor {executor} not one of {executors}; using ai

@@ row.desired-empty
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

{where}: desired is empty; treated as paused

@@ row.desired
class: interface
watch: [#parse_spec, #_desired, brickyard:src/brickyard/control/dashboard.py#render]

{where}: desired {desired} is not running/paused/N; treated as paused

@@ row.max-below
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

{where}: max {max} < desired {desired}; using {desired}

@@ row.max
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

{where}: max {raw} is not a number; using {max}

@@ two-owners
class: interface
watch: [#parse_spec, brickyard:src/brickyard/control/dashboard.py#render]

resource {resource} owned by both {first} and {second} (one owner per resource)
