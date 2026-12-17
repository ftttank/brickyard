The words testlimit.py writes when a test runs over the limit. How this file is written: prompttext.py.
mergequeue.limit_names reads the test's name from the line.

@@ over.stacks
class: interface
watch: [#_expire, #MARK, brickyard:src/brickyard/daemon/mergequeue.py#limit_names]

{nl}{mark} {nodeid} ran over {secs}s (setup, call and teardown together); its process is stopped. Stacks:{nl}

@@ over
class: interface
watch: [#_expire, #MARK, brickyard:src/brickyard/daemon/mergequeue.py#limit_names]

{mark} {nodeid} ran over {secs}s{nl}
