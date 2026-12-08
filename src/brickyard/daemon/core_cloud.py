"""Daemon tick steps (R11632): cooperation and cloud sync -- the push thread (cloud_sync / cloud_join), the
Cooperate switch, the Funnel check and what the sync results post. Called from core_merges.MergeSteps.merges.
A mixin of core.Tick sharing its state; helpers and constants from core_lib, never from core."""


class CloudSteps:
    pass
