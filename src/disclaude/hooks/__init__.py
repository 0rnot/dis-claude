"""Claude Code hook handlers.

These run as short-lived processes on every hook event, so they import only the
standard library plus this package's dependency-free modules.

**The invariant that matters: a hook always exits 0 and never writes anything
unexpected to stdout.** If the bridge is broken, Claude Code must carry on as
though it were not installed.
"""
